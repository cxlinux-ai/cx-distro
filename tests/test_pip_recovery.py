# SPDX-License-Identifier: BUSL-1.1
"""Recovery cases use temporary directories and locally constructed wheels."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ecosystem_install import main
from pip_recovery import diagnose


def wheel(directory, name, version, dependency=""):
    dist = f"{name}-{version}.dist-info"
    target = directory / f"{name}-{version}-py3-none-any.whl"
    with ZipFile(target, "w") as out:
        metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        if dependency:
            metadata += f"Requires-Dist: {dependency}\n"
        out.writestr(f"{dist}/METADATA", metadata)
        out.writestr(f"{dist}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        out.writestr(f"{dist}/RECORD", f"{dist}/METADATA,,\n{dist}/WHEEL,,\n{dist}/RECORD,,\n")
    return target


def result(error=""):
    return subprocess.CompletedProcess([], int(bool(error)), stdout=error)


class RecoveryFixture:
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.primary, self.backup = root / "primary", root / "spare wheels"
        self.primary.mkdir()
        self.backup.mkdir()
        self.base = root / "envs"
        self.current = self.base / "current"
        self.options = ["--recover-to", str(self.base), "--wheelhouse", str(self.primary),
                        "--fallback-wheels", str(self.backup)]
        self.runner = Mock(return_value=result())

    def cli(self, *args, status=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(list(args), runner=self.runner)
        self.assertEqual(code, status, out.getvalue())
        return out.getvalue()

    def apply(self, version="1.0", status=0):
        return self.cli("--apply", *self.options, "pip:cxexample@" + version, status=status)


class RecoveryTests(RecoveryFixture, unittest.TestCase):
    def test_preview_and_invalid_inputs_leave_no_release(self):
        self.assertIn("Stage cxexample==1", self.cli(*self.options, "pip:cxexample@1"))
        for packages in (["pip:cxexample"], ["gem:tool@1"], ["pip:x@1", "pip:y@2"]):
            self.cli("--apply", *self.options, *packages, status=2)
        self.cli("--apply", *self.options, "--fallback-wheels", str(self.primary), "pip:x@1", status=2)
        self.cli("--apply", "--recover-to", str(self.base), "pip:x@1", status=2)
        self.assertFalse(self.base.exists())
        self.runner.assert_not_called()

    def test_diagnosis(self):
        self.assertEqual(diagnose("ERROR: THESE PACKAGES DO NOT MATCH THE HASHES"), "integrity check")
        self.assertEqual(diagnose("No matching distribution found"), "dependencies")
        self.assertEqual(diagnose("Connection reset"), "interrupted read")
        self.assertEqual(diagnose("No space left on device"), "local storage")
        self.assertEqual(diagnose("unexpected"), "unrecognized failure")


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux symlinks and directory lock")
class LinuxRecoveryTests(RecoveryFixture, unittest.TestCase):
    def test_transient_retry_is_fresh_and_uses_only_named_sources(self):
        self.runner.side_effect = [subprocess.TimeoutExpired("pip", 120), result(), result()]
        with patch.dict(os.environ, PIP_TARGET="/outside", PIP_PREFIX="/elsewhere"):
            text = self.apply()
        self.assertIn("Retrying", text)
        first, second, check = self.runner.call_args_list
        self.assertNotEqual(first.kwargs["cwd"], second.kwargs["cwd"])
        self.assertFalse(first.kwargs["cwd"].exists())
        self.assertEqual(self.current.resolve(), second.kwargs["cwd"])
        self.assertNotIn("PIP_TARGET", second.kwargs["env"])
        self.assertNotIn("PIP_PREFIX", second.kwargs["env"])
        self.assertIn("--no-index", second.args[0])
        self.assertIn("--only-binary=:all:", second.args[0])
        self.assertEqual(check.args[0][-1], "check")

    def test_failed_check_learns_only_with_same_version_and_sources(self):
        self.runner.side_effect = [result(), result("which is not installed"), result(), result()]
        self.assertIn("Switching", self.apply())
        self.runner.side_effect = None
        self.assertIn("Trying it first", self.apply())
        self.assertIn(str(self.backup), self.runner.call_args_list[-2].args[0])
        self.assertNotIn("Trying it first", self.apply("2"))
        self.assertIn(str(self.primary), self.runner.call_args_list[-2].args[0])

    def test_repaired_primary_takes_over_when_learned_source_breaks(self):
        self.runner.side_effect = [result("No matching distribution"), result(), result()] * 2
        self.apply()
        self.assertIn("Trying it first", self.apply())
        self.assertIn(str(self.primary), self.runner.call_args_list[-2].args[0])
        self.runner.side_effect = None
        self.assertNotIn("Trying it first", self.apply())

    def test_repeated_errors_without_backup_leave_first_install_empty(self):
        self.runner.return_value = result("BadZipFile")
        self.cli("--apply", *self.options[:4], "pip:x@1", status=1)
        self.assertEqual(self.runner.call_count, 2)
        self.assertEqual(list(self.base.iterdir()), [])

    def test_does_not_replace_unmanaged_directory(self):
        self.current.mkdir(parents=True)
        self.assertIn("managed", self.apply(status=2))
        self.runner.assert_not_called()

    def test_filesystem_error_cleans_failed_environment(self):
        with patch("pip_recovery.os.replace", side_effect=OSError("full")):
            self.assertIn("unchanged", self.apply(status=1))
        self.assertEqual(list(self.base.iterdir()), [])

    def test_unknown_failure_does_not_retry_or_log_raw_output(self):
        self.runner.return_value = result("unexpected private detail")
        text = self.apply(status=1)
        self.assertNotIn("private detail", text)
        self.runner.assert_called_once()
        self.assertEqual(list(self.base.iterdir()), [])

    @unittest.skipUnless(importlib.util.find_spec("pip"), "requires host pip with --python")
    def test_real_pip_repairs_missing_dependency_and_keeps_working_version(self):
        self.runner = subprocess.run
        for source in (self.primary, self.backup):
            wheel(source, "cxexample", "1.0", "cxdependency==1.0")
            wheel(source, "cxexample", "2.0").write_bytes(b"damaged wheel")
        wheel(self.backup, "cxdependency", "1.0")
        self.assertIn("Switching", self.apply())
        previous = self.current.resolve()
        errors = self.apply("2.0", status=1)
        self.assertIn("Recovery exhausted", errors)
        self.assertEqual(self.current.resolve(), previous)
        self.assertEqual(set(self.base.iterdir()), {self.current, previous})
        version = subprocess.check_output(
            [self.current / "bin/python", "-I", "-c",
             "from importlib.metadata import version; print(version('cxexample'), version('cxdependency'))"],
            text=True)
        self.assertEqual(version.strip(), "1.0 1.0")


if __name__ == "__main__":
    unittest.main()

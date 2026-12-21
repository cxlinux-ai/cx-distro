"""Tests use private temporary stores and stub all child processes."""

import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools import package_versions as pv


class VersionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "managed versions"
        self.project = self.home / "project"
        self.nested = self.project / "src"
        self.nested.mkdir(parents=True)
        run = patch.object(subprocess, "run", side_effect=self.child)
        self.commands = run.start()
        self.addCleanup(run.stop)
        probe = patch.object(subprocess, "check_output", return_value="3.11\n")
        self.probe = probe.start()
        self.addCleanup(probe.stop)

    @staticmethod
    def child(argv, **kwargs):
        if argv[1:4] == ["-I", "-m", "venv"]:
            prefix = Path(argv[-1])
            pv.bin_dir(prefix).mkdir()
            pv.interpreter(prefix).touch()
        return subprocess.CompletedProcess(argv, 0)

    def invoke(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = pv.main(["--root", str(self.root), *map(str, args)])
        self.assertEqual(result, code, err.getvalue())
        return (err if code else out).getvalue()

    def two(self):
        self.invoke("install", "pip:tool-kit@1.0", "pip:Tool_Kit@2.0")

    def launch(self, spec, cwd):
        with patch.object(Path, "cwd", return_value=cwd):
            self.invoke("run", spec, "--", "python", "-V")
        return self.commands.call_args.kwargs["env"]["VIRTUAL_ENV"]

    def test_install_reuses_exact_version_and_normalizes_aliases(self):
        self.two()
        self.invoke("install", "pip:TOOL.Kit@1.0")
        self.assertEqual(self.commands.call_count, 4)
        listing = self.invoke("versions", "pip:tool_kit")
        self.assertIn("pip:tool-kit@1.0 ", listing)
        self.assertIn("pip:tool-kit@2.0 ", listing)
        self.assertEqual(len(listing.splitlines()), 2)
        self.invoke("versions", "pip:tool-kit@1.0", code=1)

    def test_wheelhouse_goes_to_environment_pip(self):
        self.invoke("install", "pip:demo@3", "--wheelhouse", self.project)
        argv = self.commands.call_args.args[0]
        self.assertIn("demo==3", argv)
        self.assertIn("--isolated", argv)
        self.assertEqual(argv[-3:], ["--no-index", "--find-links", str(self.project)])
        self.assertEqual(argv[0], str(pv.interpreter(self.root / "envs/pip-demo/3")))

    def test_runtime_version_checked_before_install(self):
        self.invoke("install", "python@3.12", "--python", "custom", code=1)
        self.commands.assert_not_called()
        self.invoke("install", "python@3.11", "--python", "custom")
        self.assertEqual(self.commands.call_args.args[0][0], "custom")
        self.assertIn("python@3.11", self.invoke("versions", "python"))
        self.invoke("use", "python@3.11")
        self.invoke("run", "python")
        self.assertEqual(len(self.commands.call_args.args[0]), 1)

    def test_selection_precedence_and_inherited_project(self):
        self.two()
        family = "pip:tool-kit"
        self.invoke("run", family, code=1)
        self.invoke("use", family + "@1.0")
        self.invoke("project", "set", self.project, family + "@2.0")
        default = self.launch(family, self.home)
        self.assertEqual(Path(default).name, "1.0")
        self.assertEqual(Path(self.launch(family, self.nested)).name, "2.0")
        self.assertEqual(self.launch(family + "@1.0", self.nested), default)
        self.invoke("project", "clear", self.project, family)
        self.assertEqual(self.launch(family, self.nested), default)

    def test_process_environment_is_local_and_does_not_fall_back(self):
        self.two()
        spec = "pip:tool-kit@1.0"
        fake = {"PYTHONPATH": "foreign", "PYTHONHOME": "foreign", "PATH": "system"}
        with patch.dict(os.environ, fake):
            prefix = Path(self.launch(spec, self.home))
            env = self.commands.call_args.kwargs["env"]
            self.assertEqual(env["PATH"].split(os.pathsep)[0], str(pv.bin_dir(prefix)))
            self.assertNotIn("PYTHONPATH", env)
            self.assertNotIn("PYTHONHOME", env)
            self.assertEqual(os.environ["PATH"], "system")
        self.invoke("run", spec, "--", "absent", code=1)
        self.invoke("run", spec, "--", "../outside", code=1)
        self.commands.side_effect = None
        self.commands.return_value.returncode = 19
        self.invoke("run", spec, "--", "python", "--help", code=19)

    def test_preview_then_change_only_selected_family_and_version(self):
        self.two()
        self.invoke("install", "python@3.11")
        self.invoke("use", "python@3.11")
        self.invoke("use", "pip:tool-kit@1.0")
        self.invoke("project", "set", self.project, "pip:tool-kit@1.0")
        args = ["migrate", "pip:tool-kit@1.0", "pip:tool-kit@2.0"]
        self.assertIn("2 selection(s) would change", self.invoke(*args))
        self.assertEqual(Path(self.launch("pip:tool-kit", self.nested)).name, "1.0")
        self.assertIn("2 selection(s) updated", self.invoke(*args, "--apply"))
        self.assertIn("0 selection(s)", self.invoke(*args, "--apply"))
        self.assertEqual(Path(self.launch("pip:tool-kit", self.nested)).name, "2.0")
        self.assertEqual(Path(self.launch("python", self.nested)).name, "3.11")
        self.assertEqual(Path(self.launch("pip:tool-kit@1.0", self.home)).name, "1.0")

    def test_reject_invalid_spec_and_missing_selections(self):
        for spec in (
            "pip:demo",
            "pip:demo@",
            "python@3",
            "python@../3.11",
            "pip:demo@1.",
            "pip:demo@2;exit",
            "npm:tool@3",
            "pip:../x@2",
        ):
            with self.subTest(spec=spec):
                self.invoke("install", spec, code=1)
        self.commands.assert_not_called()
        self.invoke("use", "python@3.11", code=1)
        self.invoke("project", "set", self.home / "absent", "python@3.11", code=1)
        self.invoke("project", "clear", self.project, "python@3.11", code=1)
        self.invoke("migrate", "python@3.11", "pip:demo@1", code=1)
        self.invoke("migrate", "python@3.11", "python@3.12", "--apply", code=1)

    def test_failed_install_can_retry_without_replacing_incomplete_or_existing_dirs(
        self,
    ):
        spec = "pip:example@1"
        path = pv.env_dir(self.root, "pip:example", "1")
        self.commands.side_effect = subprocess.CalledProcessError(1, "install")
        self.invoke("install", spec, code=1)
        self.assertFalse(path.exists())
        self.commands.side_effect = self.child
        self.invoke("install", spec)
        pv.interpreter(path).unlink()
        self.invoke("install", spec, code=1)
        self.assertTrue((path / ".cx-ready").exists())
        self.assertEqual(self.invoke("versions", "pip:example"), "")
        self.invoke("run", spec, code=1)

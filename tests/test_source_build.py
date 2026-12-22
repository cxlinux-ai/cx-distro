# SPDX-License-Identifier: BUSL-1.1
import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tools import source_build as sb


SRC = sb.Source("cx-example", "1:1.0", "cx-example_1.0.dsc", "1234")
RECORD = """Package: cx-example
Version: 1:1.0
Checksums-Sha256:
 1234 110 cx-example_1.0.dsc
 2345 440 cx-example_1.0.tar.xz"""


class SourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    @patch.object(sb, "output", return_value=RECORD)
    def test_pin_and_absent(self, command):
        self.assertEqual(sb.resolve("cx-example@1:1.0"), SRC)
        with self.assertRaisesRegex(ValueError, "deb-src"):
            sb.resolve("cx-example@1.0")
        for spec in ("--version", "./archive", "example@", "foo bar"):
            with self.assertRaises(ValueError):
                sb.resolve(spec)
        self.assertEqual(command.call_count, 2)

    @patch.object(sb, "output", return_value=RECORD + "\n\n" + RECORD.replace("1:1.", "2:1."))
    @patch.object(sb.subprocess, "run")
    def test_select_highest_debian_version(self, run, _):
        run.return_value.returncode = 0
        self.assertEqual(sb.resolve("cx-example").version, "2:1.0")
        run.assert_called_with(["dpkg", "--compare-versions", "2:1.0", "gt", "1:1.0"])
        run.return_value.returncode = 1
        self.assertEqual(sb.resolve("cx-example"), SRC)

    @patch.object(sb, "output", return_value="local")
    def test_same_filename_different_inputs(self, _):
        key = sb.cache_key(SRC, 1, "")
        self.assertNotEqual(key, sb.cache_key(replace(SRC, version="2:1.0"), 1, ""))
        self.assertNotEqual(key, sb.cache_key(replace(SRC, sha256="abcd"), 1, ""))
        self.assertNotEqual(key, sb.cache_key(SRC, 2, ""))
        self.assertNotEqual(key, sb.cache_key(SRC, 1, "nocheck"))
        with patch.dict(os.environ, CFLAGS="-DLOCAL_TEST=1"):
            self.assertNotEqual(key, sb.cache_key(SRC, 1, ""))

    @patch.object(sb.subprocess, "run")
    def test_dependency_check_before_build(self, run):
        desc = self.root / SRC.descriptor
        desc.write_text("source descriptor")
        sb.build(replace(SRC, sha256=sb.checksum(desc)), 3, "pkg.demo", self.root)
        cmds = [c.args[0] for c in run.call_args_list]
        self.assertEqual(cmds[0][-1], "cx-example=1:1.0")
        self.assertEqual(cmds[2], ["dpkg-checkbuilddeps", "-Ppkg.demo"])
        self.assertEqual(cmds[3][-2:], ["-j3", "-Ppkg.demo"])
        self.assertTrue(all(c.kwargs["check"] for c in run.call_args_list))

    @patch.object(sb.subprocess, "run")
    def test_mismatched_descriptor_stops_before_extract(self, run):
        (self.root / SRC.descriptor).write_text("different")
        with self.assertRaisesRegex(ValueError, "descriptor"):
            sb.build(SRC, 1, "", self.root)
        self.assertEqual(run.call_count, 1)

    @patch.object(sb, "output", return_value="cx-greet")
    @patch.object(sb, "build")
    def test_reuse_without_fetch_and_detect_damage(self, build, _):
        def emit(source, jobs, profiles, working):
            (working / "cx-greet_1.0_all.deb").write_bytes(b"local binary")

        build.side_effect = emit
        first = sb.cached_build(SRC, 1, "", self.root)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(sb.cached_build(SRC, 1, "", self.root), first)
            first["cx-greet"].write_bytes(b"truncated")
            with self.assertRaisesRegex(ValueError, "Invalid build cache"):
                sb.cached_build(SRC, 1, "", self.root)
        self.assertEqual(build.call_count, 1)

    @patch.object(sb, "output", return_value="local")
    @patch.object(sb, "build")
    def test_failed_and_empty_builds_do_not_publish(self, build, _):
        with self.assertRaisesRegex(ValueError, "Empty build"):
            sb.cached_build(SRC, 1, "", self.root)
        build.side_effect = subprocess.CalledProcessError(1, "dpkg-checkbuilddeps")
        with self.assertRaises(subprocess.CalledProcessError):
            sb.cached_build(SRC, 1, "", self.root)
        self.assertEqual(list(self.root.iterdir()), [])


@patch.object(sb.os, "geteuid", return_value=1000, create=True)
@patch.object(sb, "resolve", return_value=SRC)
@patch.object(sb, "cached_build", return_value={"cx-greet": Path("/cache/test file.deb")})
@patch.object(sb.subprocess, "run")
class CommandTests(unittest.TestCase):
    def cli(self, *extra):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return sb.main(["cx-example", *extra])

    def test_build_only(self, run, *_):
        self.assertEqual(self.cli(), 0)
        run.assert_not_called()

    def test_simulation(self, run, *_):
        self.cli("--install", "cx-greet")
        run.assert_called_once_with(
            ["apt-get", "--simulate", "--no-remove", "install", Path("/cache/test file.deb")],
            check=True,
        )

    def test_apply_requires_successful_plan(self, run, *_):
        run.side_effect = subprocess.CalledProcessError(100, "apt-get")
        with self.assertRaises(subprocess.CalledProcessError):
            self.cli("--install", "cx-greet", "--apply")
        self.assertEqual(run.call_count, 1)

    def test_explicit_install(self, run, *_):
        self.cli("--install", "cx-greet", "--apply")
        self.assertEqual(run.call_args_list[0].args[0][:2], ["apt-get", "--simulate"])
        self.assertEqual(run.call_args_list[1].args[0][:3], ["sudo", "apt-get", "--no-remove"])

    def test_invalid_options(self, run, *args):
        for flags in (("--apply",), ("--jobs", "0"), ("--profiles", "bad,,")):
            with self.assertRaises(SystemExit):
                self.cli(*flags)
        with self.assertRaisesRegex(ValueError, "Not built"):
            self.cli("--install", "not-built")
        args[-1].return_value = 0
        with self.assertRaisesRegex(ValueError, "normal user"):
            self.cli()
        run.assert_not_called()

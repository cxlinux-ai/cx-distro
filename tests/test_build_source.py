# SPDX-License-Identifier: BUSL-1.1
"""Offline tests. Only the optional Debian resolver test runs APT, always in simulation."""
import contextlib
import errno
import hashlib
import io
import json
import os
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "apt/scripts/build-source.py"
tool = runpy.run_path(str(SCRIPT))
main, install = tool["main"], tool["install"]


class BuildTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "cache with spaces"
        self.calls = []
        self.failed_tool = None
        self.dsc = b"source A"
        self.version = "1:2.0-1"
        self.source = "demo"
        self.binaries = ["demo", "demo-doc"]
        self.packages = "make 4.3\n"
        self.uid = 1000

    def command(self, args, *, cwd=None, **kwargs):
        args = list(map(str, args))
        self.assertIs(kwargs.get("check"), True)
        self.assertFalse(kwargs.get("shell"))
        self.calls.append(args)
        cmd = args[0]
        if cmd == self.failed_tool:
            raise subprocess.CalledProcessError(1, args)
        answer = ""
        if cmd == "apt-get" and "source" in args:
            if self.dsc is not None:
                (Path(cwd) / "demo.dsc").write_bytes(self.dsc)
        elif cmd == "dpkg-source":
            self.assertIn("--require-strong-checksums", args)
            (Path(cwd) / args[-1]).mkdir()
        elif cmd == "dpkg-parsechangelog":
            answer = self.version if "Version" in " ".join(args) else self.source
        elif cmd == "dpkg":
            answer = "amd64"
        elif cmd == "dpkg-query":
            answer = self.packages
        elif cmd == "dpkg-buildpackage":
            for binary in self.binaries:
                (Path(cwd).parent / f"{binary}_2.0-1_all.deb").write_text(binary)
        elif cmd == "dpkg-deb":
            answer = Path(args[-2]).read_text()
        elif cmd not in ("apt-get", "dpkg-checkbuilddeps", "sudo"):
            self.fail(f"unexpected command: {args}")
        return subprocess.CompletedProcess(args, 0, answer + "\n", "")

    def invoke(self, *args):
        self.calls.clear()
        stream = io.StringIO()
        with (patch.object(os, "geteuid", return_value=self.uid, create=True),
              patch("subprocess.run", side_effect=self.command),
              contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream)):
            rc = main(["--cache-dir", str(self.root), *args])
        self.log = stream.getvalue()
        return rc

    def commands(self):
        return [cmd[0] for cmd in self.calls]

    def test_pinned_build_with_profile_and_jobs(self):
        self.assertEqual(self.invoke("demo@1:2.0-1", "--jobs", "3", "--profile", "stage1"), 0)
        self.assertIn("demo=1:2.0-1", self.calls[0])
        self.assertIn("--only-source", self.calls[0])
        self.assertIn("--download-only", self.calls[0])
        for tool in ("dpkg-checkbuilddeps", "dpkg-buildpackage"):
            call = next(c for c in self.calls if c[0] == tool)
            self.assertIn("-Pstage1", call)
        self.assertIn("--jobs=3", next(c for c in self.calls if c[0] == "dpkg-buildpackage"))
        self.assertEqual(len(list(self.root.rglob("*.deb"))), 2)
        self.assertNotIn("sudo", self.commands())

    def test_reuse_and_invalidation(self):
        for expected, extra in [(True, []), (False, []), (True, ["--profile", "stage1"])]:
            self.assertEqual(self.invoke("demo", *extra), 0)
            self.assertEqual("dpkg-buildpackage" in self.commands(), expected)
        self.dsc = b"new release"
        self.assertEqual(self.invoke("demo"), 0)
        self.assertIn("dpkg-buildpackage", self.commands())
        self.packages = "make 4.4\n"
        self.assertEqual(self.invoke("demo"), 0)
        self.assertIn("dpkg-buildpackage", self.commands())

    def test_reproducible_build_timestamp_affects_cache_key(self):
        for epoch, rebuild in [("1700000000", True), ("1700000000", False), ("1700000001", True)]:
            with patch.dict(os.environ, {"SOURCE_DATE_EPOCH": epoch}):
                self.assertEqual(self.invoke("demo"), 0)
                self.assertEqual("dpkg-buildpackage" in self.commands(), rebuild)

    def simulate_race(self, src, dest):
        if src.name != "results":
            os.rename(src, dest)
            return dest
        dest.mkdir()
        winner = dest / "winner_2.0-1_all.deb"
        winner.write_bytes(b"winner")
        manifest = {winner.name: hashlib.sha256(b"winner").hexdigest()}
        (dest / "SHA256.json").write_text(json.dumps(manifest))
        if self.damage_winner:
            winner.write_bytes(b"corrupt")
        raise OSError(errno.ENOTEMPTY, "already published")

    def test_concurrent_publisher_is_verified_and_reused(self):
        self.damage_winner = False
        with patch.object(Path, "rename", autospec=True, side_effect=self.simulate_race):
            self.assertEqual(self.invoke("demo", "--install", "winner", "--simulate"), 0, self.log)
        self.assertIn("Cache hit", self.log)
        self.assertEqual(Path(self.calls[-1][-1]).name, "winner_2.0-1_all.deb")
        self.assertEqual(len(list(self.root.rglob("*.deb"))), 1)

    def test_concurrent_publisher_with_damaged_artifact_stops_installation(self):
        self.damage_winner = True
        with patch.object(Path, "rename", autospec=True, side_effect=self.simulate_race):
            self.assertNotEqual(self.invoke("demo", "--install", "winner"), 0)
        self.assertIn("Cached artifacts changed", self.log)
        self.assertNotIn("sudo", self.commands())

    def test_unrelated_publish_failure_is_not_swallowed(self):
        def fail_publish(src, dest):
            if src.name == "results":
                raise PermissionError("cannot publish")
            os.rename(src, dest)

        with patch.object(Path, "rename", autospec=True, side_effect=fail_publish):
            self.assertNotEqual(self.invoke("demo", "--install", "demo"), 0)
        self.assertIn("cannot publish", self.log)
        self.assertNotIn("sudo", self.commands())

    def test_corrupt_or_missing_artifact_never_installed(self):
        self.assertEqual(self.invoke("demo"), 0)
        path = next(self.root.rglob("demo_*.deb"))
        path.write_bytes(b"corrupt")
        self.assertNotEqual(self.invoke("demo", "--install", "demo"), 0)
        self.assertNotIn("sudo", self.commands())
        path.unlink()
        self.assertNotEqual(self.invoke("demo", "--install", "demo"), 0)
        self.assertNotIn("sudo", self.commands())

    def test_missing_build_deps_show_remedy(self):
        self.failed_tool = "dpkg-checkbuilddeps"
        self.assertNotEqual(self.invoke("demo", "--install", "demo"), 0)
        self.assertIn("build-dep", self.log)
        self.assertNotIn("dpkg-buildpackage", self.commands())
        self.assertNotIn("sudo", self.commands())

    def test_command_failures_do_not_publish_partial_results(self):
        for self.failed_tool in ("apt-get", "dpkg-source", "dpkg-buildpackage"):
            with self.subTest(tool=self.failed_tool):
                self.assertNotEqual(self.invoke("demo", "--install", "demo"), 0)
                self.assertNotIn("sudo", self.commands())
                self.assertFalse(list(self.root.rglob("*.deb")))

    def test_wrong_source_or_version(self):
        for name in ("other", "demo@1.0"):
            self.assertNotEqual(self.invoke(name), 0)
            self.assertNotIn("dpkg-buildpackage", self.commands())

    def test_missing_source_or_binary(self):
        self.binaries = []
        self.assertNotEqual(self.invoke("demo"), 0)
        self.dsc = None
        self.assertNotEqual(self.invoke("demo"), 0)
        self.assertNotIn("dpkg-source", self.commands())

    def test_explicit_binary_only(self):
        self.assertEqual(self.invoke("demo", "--install", "demo-doc"), 0)
        call = self.calls[-1]
        self.assertEqual(call[:5], ["sudo", "--", "apt-get", "--no-remove", "--with-source"])
        self.assertEqual(Path(call[5]).name, "demo_2.0-1_all.deb")
        self.assertEqual(call[6:-1], ["install"])
        self.assertTrue(Path(call[-1]).is_absolute())
        self.assertEqual(Path(call[-1]).name, "demo-doc_2.0-1_all.deb")
        self.assertNotEqual(self.invoke("demo", "--install", "absent"), 0)
        self.assertNotIn("sudo", self.commands())

    def test_siblings_are_candidates_not_install_targets(self):
        self.binaries = ["demo", "demo-common", "demo-doc"]
        self.assertEqual(self.invoke("demo", "--install", "demo", "--simulate"), 0)
        args = self.calls[-1]
        sources = [Path(args[i + 1]).name for i, value in enumerate(args) if value == "--with-source"]
        self.assertCountEqual(sources, ["demo-common_2.0-1_all.deb", "demo-doc_2.0-1_all.deb"])
        targets = args[args.index("install") + 1:]
        self.assertEqual([Path(p).name for p in targets], ["demo_2.0-1_all.deb"])

    @unittest.skipUnless(shutil.which("apt-get") and shutil.which("dpkg-deb"), "Debian tools required")
    def test_apt_simulation_can_resolve_a_local_only_dependency(self):
        # Empty status and source lists keep this independent of installed packages and archives.
        self.root.mkdir()
        config = self.root / "apt.conf"
        status = self.root / "status"
        status.touch()
        (self.root / "lists").mkdir()
        config.write_text(
            f'Dir::State::status "{status}";\nDir::State::lists "{self.root / "lists"}";\n'
            'Dir::Etc::sourcelist "-";\nDir::Etc::sourceparts "-";\n'
            'Dir::Cache::pkgcache "";\nDir::Cache::srcpkgcache "";\n'
        )
        files = []
        for name in ("cx-test-demo", "cx-test-common", "cx-test-extra"):
            control = self.root / name / "DEBIAN/control"
            control.parent.mkdir(parents=True)
            control.write_text(
                f"Package: {name}\nArchitecture: all\nVersion: 1\nDescription: Local fixture\n"
                "Maintainer: Tests <test@example.invalid>\n"
                + ("Depends: cx-test-common (= 1)\n" if name == "cx-test-demo" else "")
            )
            files.append(self.root / f"{name}_1_all.deb")
            subprocess.run(["dpkg-deb", "--build", "--root-owner-group", control.parents[1], files[-1]],
                           check=True, stdout=subprocess.DEVNULL)

        run = subprocess.run
        plans = []

        def simulate(command, **kwargs):
            if command[0] == "dpkg-deb":
                return run(command, **kwargs)
            self.assertEqual(command[0], "apt-get")
            self.assertIn("--simulate", command)
            result = run(command, capture_output=True, text=True, **kwargs)
            plans.append(result.stdout)
            return result

        with patch.dict(os.environ, {"APT_CONFIG": str(config), "LC_ALL": "C"}), \
                patch("subprocess.run", side_effect=simulate):
            with self.assertRaises(subprocess.CalledProcessError):
                install(files[:1], "cx-test-demo", True)
            install(files, "cx-test-demo", True)
        self.assertIn("Inst cx-test-common ", plans[0])
        self.assertIn("Inst cx-test-demo ", plans[0])
        self.assertNotIn("Inst cx-test-extra ", plans[0])

    def test_simulation_never_requests_privileges(self):
        self.assertEqual(self.invoke("demo", "--install", "demo", "--simulate"), 0)
        self.assertIn("--simulate", self.calls[-1])
        self.assertIn("--no-remove", self.calls[-1])
        self.assertNotIn("sudo", self.commands())

    @unittest.skipUnless(os.name == "posix", "POSIX cache permissions")
    def test_refuse_shared_cache(self):
        self.root.mkdir()
        self.root.chmod(0o720)
        self.assertNotEqual(self.invoke("demo"), 0)
        self.assertFalse(self.calls)

    @unittest.skipUnless(os.name == "posix", "POSIX symlinks")
    def test_refuse_redirected_cache(self):
        self.assertEqual(self.invoke("demo"), 0)
        entry = next(self.root.iterdir())
        renamed = entry.with_name("other")
        entry.rename(renamed)
        entry.symlink_to(renamed)
        self.assertNotEqual(self.invoke("demo", "--install", "demo"), 0)
        self.assertNotIn("sudo", self.commands())

    def test_install_failure_is_reported_and_build_can_be_reused(self):
        self.failed_tool = "sudo"
        self.assertNotEqual(self.invoke("demo", "--install", "demo"), 0)
        self.failed_tool = None
        self.assertEqual(self.invoke("demo", "--install", "demo", "--simulate"), 0)
        self.assertNotIn("dpkg-buildpackage", self.commands())

    def test_refuse_root(self):
        self.uid = 0
        self.assertNotEqual(self.invoke("demo"), 0)
        self.assertFalse(self.calls)

    def test_invalid_inputs_never_reach_apt(self):
        for args in (["a/b"], ["demo@-bad"], ["demo;id"], ["demo", "--jobs", "0"],
                     ["demo", "--profile", "../bad"], ["demo", "--simulate"],
                     ["demo", "--install", "x.deb;id"]):
            with self.subTest(args=args):
                with self.assertRaises(SystemExit) as error:
                    self.invoke(*args)
                self.assertEqual(error.exception.code, 2)
                self.assertFalse(self.calls)


if __name__ == "__main__":
    unittest.main()

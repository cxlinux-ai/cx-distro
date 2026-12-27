"""Unprivileged collection recovery tests. No package manager process is run."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import collection_manager as cm  # noqa: E402


def failure(reason):
    return (
        "E: Failed to fetch https://example.invalid/404/never-print-this.deb  "
        f"{reason}\nE: Some files failed to download\n"
    )


MISSING = failure("404 Not Found")
DAMAGED = failure("Hash Sum mismatch")
BUSY = failure("503 Service Unavailable")


class Apt:
    """Scripted output for each subprocess. Keep command lines for assertions."""

    def __init__(self, *results):
        self.results = iter(results)
        self.commands = []
        self.folders = []

    def __call__(self, args, **kwargs):
        self.commands.append(args)
        if kwargs["check"]:
            assert "--no-download" in args and "--download-only" not in args
            assert "stdin" not in kwargs and "stdout" not in kwargs
        else:
            assert kwargs["env"]["LC_ALL"] == "C"
            assert kwargs["stdin"] == subprocess.DEVNULL
            assert "--download-only" in args or "update" in args
        if "--download-only" in args:
            config = Path(args[args.index("-c") + 1])
            assert config.read_text().strip() == "#clear APT::Install::Post-Invoke-Success;"
        else:
            assert "-c" not in args
        for arg in args:
            if arg.startswith(("Dir::State::lists=", "Dir::Cache::archives=")):
                folder = Path(arg.partition("=")[2])
                assert folder.is_dir()
                self.folders.append(folder)
        value = next(self.results)
        if isinstance(value, BaseException):
            raise value
        if isinstance(value, tuple):
            return subprocess.CompletedProcess(args, value[0], stdout=value[1])
        return subprocess.CompletedProcess(args, 100 if value else 0, stdout=value)

    @property
    def stages(self):
        return [args for args in self.commands if "--download-only" in args]


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = cm.CollectionStore(self.root / "store")
        home = patch.object(cm.Path, "home", return_value=self.root)
        home.start()
        self.addCleanup(home.stop)
        self.hint = self.root / ".cache" / "cx" / "apt-retry"
        self.manifest("base", "libfoo:amd64@1:2.0-1")
        self.manifest("app", "libfoo:amd64@1:2.0-1, g++", "dependencies: [base]")
        self.stderr = io.StringIO()
        logs = contextlib.redirect_stderr(self.stderr)
        logs.__enter__()
        self.addCleanup(logs.__exit__, None, None, None)

    def manifest(self, name, packages, extra=""):
        path = self.root / f"{name}.yaml"
        path.write_text(f'collection: {name}\nversion: "1.0.0"\npackages: [{packages}]\n{extra}\n')
        self.store.import_file(path, replace=True)

    def install(self, apt, **kwargs):
        try:
            return cm.install_collection(self.store, "app", runner=apt, recover=True, **kwargs)
        finally:
            for folder in apt.folders:
                self.assertFalse(folder.exists())
                self.assertFalse(folder.parent.exists())
            self.assertNotIn("never-print-this", self.stderr.getvalue())

    def test_confirm_only_the_final_install_and_keep_exact_pins(self):
        for yes in (False, True):
            apt = Apt("", "")
            self.assertEqual(self.install(apt, assume_yes=yes), ["libfoo:amd64@1:2.0-1", "g++"])
            first, final = apt.commands
            for args in apt.commands:
                self.assertIn("--no-remove", args)
                self.assertIn("APT::Cmd::Pattern-Only=true", args)
                self.assertEqual(args[-3:], ["--", "libfoo:amd64=1:2.0-1", "g++:native"])
            self.assertEqual("-y" in final, yes)
            self.assertNotIn("--yes", final)
            self.assertIn("--yes", first)
            for flag in ("--allow-downgrades", "--allow-change-held-packages"):
                self.assertEqual(flag in first, not yes)
                self.assertNotIn(flag, final)
            self.assertEqual(apt.folders[0], apt.folders[1])
            self.assertFalse(self.hint.exists())

    def test_literal_plus_and_empty_plan(self):
        apt = Apt("", "")
        self.manifest("plus", "tool@1.0+, test++:amd64, lib@1.0++")
        cm.install_collection(self.store, "plus", recover=True, runner=apt)
        for args in apt.commands:
            self.assertEqual(args[-3:], ["tool=1.0[+]", "test++:amd64", "lib=1.0+[+]"])
        with self.assertRaisesRegex(cm.CollectionError, "no packages"):
            cm._recover_install([], False, Apt())

    def test_unattended_version_changes_require_review(self):
        for message in ("Packages were downgraded", "Held packages were changed"):
            apt = Apt(f"E: {message} and -y was used without explicit approval.")
            with self.assertRaisesRegex(cm.CollectionError, "without --yes"):
                self.install(apt, assume_yes=True)
            self.assertEqual(len(apt.commands), 1)

    def test_missing_dependency_or_archive_refreshes_once_in_private(self):
        missing = "x : Depends: y but it is not installable\nE: Unable to correct problems, you have held broken packages."
        for diagnostic in (
            MISSING,
            failure("410 Gone"),
            missing,
            missing.replace("it is not installable", "1:1.0-1 is to be installed"),
            missing.replace("it is not installable", "it is not going to be installed"),
            "E: Unable to locate package y",
            missing + "\nE: The following information from --solver 3.0 may provide additional context:",
            "E: Unable to locate package x.y\nE: Couldn't find any package by glob 'x.y'",
            "E: Package 'y' has no installation candidate",
            "E: Version '2' for 'z' was not found",
        ):
            with self.subTest(diagnostic=diagnostic):
                apt = Apt(diagnostic, "", "", "")
                self.install(apt)
                first, refresh, retry, final = apt.commands
                self.assertIn("--error-on=any", refresh)
                self.assertIn("update", refresh)
                lists = next(a for a in refresh if a.startswith("Dir::State::lists="))
                self.assertNotIn(lists, first)
                self.assertIn(lists, retry)
                self.assertIn(lists, final)
                self.assertEqual(retry[-3:], first[-3:])
                self.assertNotEqual(apt.folders[0], apt.folders[-1])

    def test_in_place_archives_are_not_downloads(self):
        apt = Apt((0, "Get:1 file:/media/offline ./ libfoo 1.0\nDownload complete"))
        with self.assertRaisesRegex(cm.CollectionError, "Local media"):
            self.install(apt)
        self.assertEqual(len(apt.commands), 1)

    def test_bad_index_stops_before_retry_and_dpkg(self):
        apt = Apt(MISSING, "E: The repository is not signed")
        with self.assertRaisesRegex(cm.CollectionError, "index refresh failed"):
            self.install(apt)
        self.assertEqual(len(apt.commands), 2)
        self.assertFalse(self.hint.exists())

    def test_unknown_mixed_and_permanent_errors_do_not_trigger_a_retry(self):
        for diagnostic in (
            failure("401 Unauthorized"),
            failure("403 Forbidden"),
            failure("Certificate verification failed"),
            DAMAGED + "E: No space left on device",
            BUSY + failure("403 Forbidden"),
            "E: Failed to fetch https://example.invalid/503",
            "E: Some files failed to download",
            "E: Could not get lock",
            "x : Conflicts: y but 1 is to be installed\nE: Unable to correct problems",
            "unrecognized diagnostics",
            (1, BUSY),
        ):
            apt = Apt(diagnostic)
            with self.assertRaisesRegex(cm.CollectionError, "preparation failed") as err:
                self.install(apt)
            self.assertEqual(len(apt.commands), 1)
            if diagnostic == failure("401 Unauthorized"):
                self.assertIn("access denied", str(err.exception))
                self.assertNotIn("never-print-this", str(err.exception))

    def test_both_remedies_are_bounded_even_if_the_failure_changes(self):
        for results in [(MISSING, "", MISSING), (BUSY, DAMAGED), (DAMAGED, MISSING, "", BUSY)]:
            apt = Apt(*results)
            with self.assertRaisesRegex(cm.CollectionError, "preparation failed"):
                self.install(apt)
            self.assertLessEqual(len(apt.stages), 3)
            self.assertFalse(self.hint.exists())
            self.assertFalse(any("--no-download" in args for args in apt.commands))

    def test_mixed_failures_use_only_the_remaining_remedy(self):
        mixed = DAMAGED + MISSING
        for results in [(MISSING, "", mixed), (BUSY, mixed, "")]:
            apt = Apt(*results, "", "")
            self.install(apt)
            self.assertEqual(len(apt.stages), 3)
            self.assertEqual(sum("update" in call for call in apt.commands), 1)
            self.assertIn("Acquire::http::No-Cache=true", apt.stages[-1])
            self.assertFalse(self.hint.exists())

    def test_recover_in_both_orders_and_never_install_per_attempt(self):
        for results in [(MISSING, "", DAMAGED), (BUSY, MISSING, "")]:
            apt = Apt(*results, "", "")
            self.install(apt)
            self.assertEqual(len(apt.stages), 3)
            self.assertEqual(sum("--no-download" in args for args in apt.commands), 1)
            self.assertIn("Acquire::http::No-Cache=true", apt.stages[-1])
            self.assertFalse(self.hint.exists())

    def test_learn_only_a_successful_transfer_fix_for_the_same_plan_and_one_hour(self):
        apt = Apt(DAMAGED, "", "")
        self.install(apt)
        fresh = "Acquire::https::No-Cache=true"
        self.assertNotIn(fresh, apt.stages[0])
        self.assertIn(fresh, apt.stages[1])
        self.assertEqual(len(self.hint.read_bytes()), 32)
        self.assertNotIn(b"libfoo", self.hint.read_bytes())
        same = Apt("", "")
        self.install(same)
        self.assertIn(fresh, same.stages[0])
        other = Apt("", "")
        cm.install_collection(self.store, "base", recover=True, runner=other)
        self.assertNotIn(fresh, other.stages[0])
        old = time.time() - 3601
        os.utime(self.hint, (old, old))
        expired = Apt("", "")
        self.install(expired)
        self.assertNotIn(fresh, expired.stages[0])

    def test_cache_problems_are_advisory(self):
        with patch.object(cm.Path, "is_file", side_effect=OSError):
            self.assertFalse(cm._recent_retry(self.hint, b"anything"))
        self.hint.parent.parent.touch()
        self.install(Apt(failure("File has unexpected size"), "", ""))
        self.assertFalse(self.hint.exists())

    def test_do_not_replay_a_failed_apply_or_store_its_hint(self):
        apt = Apt(BUSY, "", subprocess.CalledProcessError(100, ["apt-get"]))
        with self.assertRaisesRegex(cm.CollectionError, "dpkg --audit"):
            self.install(apt)
        self.assertEqual(len(apt.commands), 3)
        self.assertFalse(self.hint.exists())

    def test_cancel_and_missing_executable_cleanup(self):
        with self.assertRaises(KeyboardInterrupt):
            self.install(Apt(KeyboardInterrupt()))
        with self.assertRaisesRegex(cm.CollectionError, "package installation failed"):
            self.install(Apt(FileNotFoundError()))

    def test_avoid_non_package_actions(self):
        for target in [
            "foo-",
            "foo-:amd64",
            "foo-@1",
            "foo@1.0-",
            "foo@1.0[+]",
            "file.deb/other",
            "./relative.deb",
            "foo*",
            "a=b",
            "app:amd64-",
        ]:
            with self.subTest(target=target):
                self.manifest("bad", f'"{target}"')
                with self.assertRaisesRegex(cm.CollectionError, "plain Debian"):
                    cm.install_collection(self.store, "bad", recover=True, runner=Apt())

    def test_cli_requires_explicit_opt_in(self):
        for flags in [[], ["--recover"]]:
            with (
                patch.object(cm, "install_collection", return_value=[]) as install,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                code = cm.main(["--store", str(self.store.root), "install", "app", *flags])
            self.assertEqual(code, 0)
            self.assertEqual(install.call_args.kwargs["recover"], bool(flags))
            self.assertFalse(install.call_args.kwargs["assume_yes"])

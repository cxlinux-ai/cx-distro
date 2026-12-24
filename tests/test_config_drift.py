# SPDX-License-Identifier: BUSL-1.1
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import config_drift as drift


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux file semantics")
class DriftTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.store = self.root / "local config #1"
        self.file = self.root / "cx.yaml"
        self.file.write_bytes(b"level: INFO\n")
        self.file.chmod(0o640)
        self.db = self.store / "prod.sqlite3"

    def cli(self, *args, expected=0):
        log = io.StringIO()
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            rc = drift.main(["--store", str(self.store), *map(str, args)])
        self.assertEqual(rc, expected, log.getvalue())
        return log.getvalue()

    def test_capture_is_private_and_immutable(self):
        self.cli("capture", "prod", self.file)
        self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.cli("check", "prod"), "")
        self.assertEqual(self.cli("history", "prod"), "")
        self.file.write_text("another value")
        self.cli("capture", "prod", self.file, expected=2)
        self.assertIn("-level: INFO", self.cli("check", "prod", "--diff", expected=1))

    def test_failed_capture_leaves_no_partial_baseline(self):
        bad = self.root / "invalid"
        self.cli("capture", "prod", self.file, bad, expected=2)
        for body in [b"null\0value", b"\xff", b"x" * (drift.MAX_BYTES + 1)]:
            bad.write_bytes(body)
            self.cli("capture", "prod", self.file, bad, expected=2)
        self.cli("capture", "prod", self.file, self.file, expected=2)
        self.assertFalse(self.db.exists())
        self.assertFalse(list(self.store.iterdir()))
        self.cli("check", "prod", expected=2)
        self.assertFalse(self.db.exists())

    def test_diff_is_explicit_and_recovery_is_recorded(self):
        self.cli("capture", "prod", self.file)
        self.file.write_bytes("level: café".encode())
        self.file.chmod(0o600)
        self.assertEqual(self.cli("check", "prod", expected=1), f"changed: {self.file}\n")
        out = self.cli("check", "prod", "--diff", expected=1)
        self.assertIn("0640 -> 0600", out)
        self.assertIn("\n-level: INFO\n+level: café\n", out)
        self.assertIn("No newline", out)
        self.assertEqual(self.file.read_text(), "level: café")
        self.file.write_bytes(b"level: INFO\n")
        self.file.chmod(0o640)
        self.assertIn("clean:", self.cli("check", "prod"))
        events = self.cli("history", "prod")
        self.assertNotIn("café", events)
        self.assertEqual([e.split("\t")[-1] for e in events.splitlines()], ["changed", "clean"])

    def test_explicit_repair_restores_multiple_files_exactly(self):
        second = self.root / "other.conf"
        second.write_bytes(b"value = 1\r\n")
        self.cli("capture", "prod", self.file, second)
        self.file.unlink()
        second.write_bytes(b"value = 3\n")
        second.chmod(0o600)
        out = self.cli("check", "prod", "--diff", expected=1)
        self.assertIn("missing:", out)
        self.assertIn("changed:", out)
        self.assertFalse(self.file.exists())
        out = self.cli("check", "prod", "--restore")
        self.assertEqual(out.count("restored:"), 2)
        self.assertEqual(self.file.read_bytes(), b"level: INFO\n")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o640)
        self.assertEqual(second.read_bytes(), b"value = 1\r\n")
        self.assertEqual(self.cli("check", "prod"), "")
        self.assertEqual(len(self.cli("history", "prod").splitlines()), 4)

    def test_watch_deduplicates_and_counts_subsequent_edits(self):
        self.cli("capture", "prod", self.file)
        edits = iter(["same", "same", "other", "level: INFO\n", None])

        def update(interval):
            self.assertEqual(interval, 0.25)
            content = next(edits)
            if content is None:
                raise KeyboardInterrupt
            self.file.write_text(content)

        with patch.object(drift.time, "sleep", side_effect=update):
            alerts = self.cli("watch", "prod", "--interval", ".25", expected=130)
        self.assertEqual(alerts.count("changed:"), 2)
        self.assertEqual(alerts.count("clean:"), 1)
        self.assertIn("\tchanged\t2", self.cli("history", "prod", "--summary"))

    def test_watch_repair(self):
        self.cli("capture", "prod", self.file)
        self.file.write_text("modified")
        with patch.object(drift.time, "sleep", side_effect=[None, KeyboardInterrupt]):
            log = self.cli("watch", "prod", "--restore", expected=130)
        self.assertEqual(log.count("restored:"), 1)
        self.assertEqual(self.file.read_text(), "level: INFO\n")

    def test_refuse_links_special_files_and_store_contents(self):
        other = self.root / "unrelated"
        other.write_text("unrelated")
        self.cli("capture", "prod", self.file)
        self.file.unlink()
        self.file.symlink_to(other)
        self.cli("check", "prod", "--restore", expected=2)
        self.file.unlink()
        os.link(other, self.file)
        self.cli("check", "prod", "--restore", expected=2)
        self.assertEqual(other.read_text(), "unrelated")
        self.file.unlink()
        os.mkfifo(self.file)
        self.cli("check", "prod", "--restore", expected=2)
        self.cli("capture", "other", self.db, expected=2)
        self.assertFalse((self.store / "other.sqlite3").exists())

    def test_edit_during_restore_is_not_overwritten(self):
        self.cli("capture", "prod", self.file)
        self.file.write_text("first edit")
        real = drift.inspect_file
        first = real(self.file)

        def changed(path):
            if path.read_text() == "first edit":
                path.write_text("new edit")
                return first
            return real(path)

        with patch.object(drift, "inspect_file", side_effect=changed):
            self.cli("check", "prod", "--restore", expected=2)
        self.assertEqual(self.file.read_text(), "new edit")
        self.assertEqual(set(self.root.iterdir()), {self.file, self.store})

    def test_inherited_attributes_block_restore_before_chmod(self):
        self.cli("capture", "prod", self.file)
        self.file.write_text("local edit")

        def inherited(target):
            return ["system.posix_acl_access"] if isinstance(target, int) else []

        for missing in (False, True):
            if missing:
                self.file.unlink()
            with self.subTest(missing=missing), patch.object(os, "listxattr", side_effect=inherited), \
                    patch.object(os, "fchmod") as chmod:
                before = set(self.root.iterdir())
                output = self.cli("check", "prod", "--restore", expected=2)
                self.assertIn("inherited extended attributes", output)
                chmod.assert_not_called()
                self.assertEqual(set(self.root.iterdir()), before)
                if not missing:
                    self.assertEqual(self.file.read_text(), "local edit")
        self.assertNotIn("restored", self.cli("history", "prod"))

    def test_attributes_in_final_verification_are_not_success(self):
        self.cli("capture", "prod", self.file)
        self.file.unlink()
        with patch.object(os, "listxattr", side_effect=[[], ["user.extra"]]):
            output = self.cli("check", "prod", "--restore", expected=2)
        self.assertIn("verification failed", output)
        self.assertNotIn("restored", self.cli("history", "prod"))

    def test_bad_permissions_and_metadata(self):
        self.cli("capture", "prod", self.file)
        self.file.write_text("manual edit")
        with patch.object(os, "listxattr", return_value=["user.custom"]):
            self.cli("check", "prod", "--restore", expected=2)
        self.assertEqual(self.file.read_text(), "manual edit")
        self.db.chmod(0o640)
        self.cli("check", "prod", expected=2)
        self.store.chmod(0o755)
        self.cli("check", "prod", expected=2)

    def test_attributes_and_ownership(self):
        with patch.object(os, "listxattr", return_value=["user.x"]):
            self.cli("capture", "prod", self.file, expected=2)
        observed = drift.inspect_file(self.file)
        saved = observed._replace(uid=observed.uid + 1)
        with self.assertRaisesRegex(ValueError, "ownership"):
            drift.restore(self.file, saved, observed)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            drift.show_diff(self.file, saved, observed)
        self.assertIn("uid:gid", out.getvalue())

    def test_detect_changed_read_and_failed_replace(self):
        with patch.object(os.path, "samestat", return_value=False):
            self.cli("capture", "prod", self.file, expected=2)
        self.cli("capture", "prod", self.file)
        self.file.write_text("still here")
        with patch.object(os, "replace"):
            self.assertIn("verification failed", self.cli("check", "prod", "--restore", expected=2))
        self.assertEqual(self.file.read_text(), "still here")
        self.assertNotIn("restored", self.cli("history", "prod"))

    def test_bad_arguments(self):
        for args in [("capture", "prod"), ("check", "prod", self.file),
                     ("check", "../other"), ("check", "prod", "--interval", "5"), ("history", "prod", "--restore"),
                     ("watch", "prod", "--interval", "nan"), ("check", "prod", "--summary")]:
            with self.subTest(args=args), self.assertRaises(SystemExit) as exc:
                self.cli(*args)
            self.assertEqual(exc.exception.code, 2)


if __name__ == "__main__":
    unittest.main()

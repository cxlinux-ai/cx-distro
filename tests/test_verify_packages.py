# SPDX-License-Identifier: BUSL-1.1
"""All signing keys, metadata and payloads belong to a throwaway test repository."""

import contextlib
import gzip
import hashlib
import importlib.util
import io
import json
import lzma
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "apt/scripts/verify-packages.py"
spec = importlib.util.spec_from_file_location("verify_packages", SCRIPT)
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)


class MetadataTests(unittest.TestCase):
    def test_bad_fields(self):
        for body in (b"one", b" invalid", b"Package: a\nPACKAGE: b", b": empty"):
            with self.subTest(body=body), self.assertRaises(ValueError):
                list(verify.paragraphs(body))
        with self.assertRaises(ValueError):
            verify.field({"foo": ["a", "b"]}, "foo")
        with self.assertRaises(ValueError):
            verify.release_date({"date": ["Fri, 06 Feb 2026 12:00:00"]}, "date")
        with self.assertRaises(ValueError):
            verify.read_limited(io.BytesIO(b"abc"), 2)

    def test_arch_and_digest(self):
        record = (b"Package: cx-demo\nVersion: 1\nArchitecture: arm64\n"
                  b"Size: 123\nSHA256: " + b"f" * 64 + b"\n\n")
        with self.assertRaisesRegex(ValueError, "no packages"):
            verify.packages(record, "amd64")
        rows = verify.packages(record + record.replace(b"arm64", b"all"), "arm64")
        self.assertEqual(len(rows), 2)
        for data in (record + record, record.replace(b"f" * 64, b"bad"), record.replace(b"123", b"0x1")):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "ambiguous or malformed"):
                verify.packages(data, "arm64")

    def test_query(self):
        with self.assertRaises(ValueError):
            verify.installed("*")
        output = "installed\tfoo\t1\tamd64\nconfig-files\tbar\t1\tall\n"
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)):
            self.assertEqual(verify.installed("foo:amd64"), [("foo", "1", "amd64")])
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "")):
            with self.assertRaisesRegex(ValueError, "no installed"):
                verify.installed(None)

    def test_unexpected_tar_member(self):
        cases = [("../bad", tarfile.REGTYPE), ("/abs", tarfile.REGTYPE), ("fifo", tarfile.FIFOTYPE)]
        for name, kind in cases:
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w") as tar:
                info = tarfile.TarInfo(name)
                info.type = kind
                tar.addfile(info)
            buffer.seek(0)
            with self.assertRaises(ValueError):
                verify.compare_payload(buffer, Path("/"))

    def test_empty_cache_and_bad_names(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            key = ("demo", "1", "amd64")
            self.assertEqual(verify.check_installed(key, None, path, path)["status"], "unverified")
            self.assertIn("no cached", verify.check_installed(key, (1, "x"), path, path)["reason"])
            with self.assertRaises(ValueError):
                verify.check_installed(("a/b", "1", "all"), (1, "x"), path, path)


def checksum(data):
    return hashlib.sha256(data).hexdigest()


@unittest.skipUnless(sys.platform.startswith("linux") and
                     all(shutil.which(cmd) for cmd in ("gpg", "gpgv", "gpgconf", "dpkg-deb")),
                     "requires Linux, GnuPG, gpgv and dpkg-deb")
class SignedIndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.base = Path(temp.name)
        cls.gnupg = cls.base / "gnupg"
        cls.gnupg.mkdir(mode=0o700)
        cls.addClassCleanup(subprocess.run, ["gpgconf", "--homedir", str(cls.gnupg), "--kill", "gpg-agent"],
                            capture_output=True, timeout=15)
        cls.gpg("--quick-generate-key", "Local test <test@example.invalid>", "ed25519", "sign", "0")
        cls.ring = cls.base / "archive.gpg"
        cls.ring.write_bytes(cls.gpg("--export"))
        cls.payload = cls.base / "payload"
        control = cls.payload / "DEBIAN"
        control.mkdir(parents=True)
        (control / "control").write_text("Package: cx-demo\nVersion: 1:1\nArchitecture: all\n"
                                         "Maintainer: Local <test@example.invalid>\nDescription: test\n")
        cls.known = cls.base / "known"
        cls.known.write_text("demo")
        target = cls.payload / cls.known.relative_to("/")
        target.parent.mkdir(parents=True)
        target.write_bytes(cls.known.read_bytes())
        target.with_name("alias").symlink_to("known")
        cls.alias = cls.base / "alias"
        cls.alias.symlink_to("known")
        cls.archive = cls.base / "cx-demo_1%3a1_all.deb"
        subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(cls.payload), str(cls.archive)],
                       check=True, capture_output=True, timeout=15)
        cls.original = cls.archive.read_bytes()
        cls.pkg = ("cx-demo", "1:1", "all")
        cls.data = (f"Package: cx-demo\nVersion: 1:1\nArchitecture: all\nSize: {len(cls.original)}\n"
                    f"SHA256: {checksum(cls.original)}\nDescription: demo\n details\n").encode()

    @classmethod
    def gpg(cls, *options):
        args = ["gpg", "--no-options", "--homedir", str(cls.gnupg), "--batch", "--yes",
                "--pinentry-mode", "loopback", "--passphrase", "", *options]
        return subprocess.run(args, capture_output=True, timeout=30, check=True).stdout

    def setUp(self):
        self.archive.write_bytes(self.original)
        self.known.write_text("demo")
        self.alias.unlink(missing_ok=True)
        self.alias.symlink_to("known")
        self.raw = self.base / "Release"
        self.clear = self.base / "InRelease"
        self.sig = self.base / "Release.gpg"
        self.now = datetime.now(timezone.utc)
        self.index()

    def index(self, suffix="", detached=False, date=None, expiry=None, entries=1):
        self.packages = self.base / ("Packages" + suffix)
        blob = {"": bytes, ".gz": gzip.compress, ".xz": lzma.compress}[suffix](self.data)
        self.packages.write_bytes(blob)
        row = f" {checksum(blob)} {len(blob)} main/binary-amd64/Packages{suffix}\n"
        release = f"Origin: CX Linux\nSuite: stable\nDate: {format_datetime(date or self.now)}\n"
        if expiry:
            release += f"Valid-Until: {format_datetime(expiry)}\n"
        self.raw.write_text(release + "SHA256:\n" + row * entries)
        if detached:
            self.gpg("--armor", "--output", str(self.sig), "--detach-sign", str(self.raw))
        else:
            self.gpg("--output", str(self.clear), "--clearsign", str(self.raw))
        self.args = ["--origin", "CX Linux", "--suite", "stable", "--index", str(self.packages),
                     "--keyring", str(self.ring), "--archives", str(self.base)]
        self.args.extend(["--release", str(self.raw), "--signature", str(self.sig)] if detached
                         else ["--release", str(self.clear)])

    def run_cli(self, *extra, expected=0, human=False):
        command = self.args + ([] if human else ["--json"]) + list(map(str, extra))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = verify.main(command)
        self.assertEqual(code, expected, out.getvalue())
        return out.getvalue() if human else json.loads(out.getvalue())

    def test_clear_and_detached(self):
        for suffix, detached in [("", False), (".gz", True), (".xz", False)]:
            with self.subTest(suffix=suffix):
                self.index(suffix, detached, expiry=self.now + timedelta(days=1))
                result = self.run_cli("--deb", self.archive)
                self.assertEqual(result["results"][0]["package"], "cx-demo 1:1 all")
                self.assertTrue(result["signers"])
                self.assertTrue(result["valid_until"])
                self.assertIn("1/1 verified", self.run_cli("--deb", self.archive, human=True))

    def test_wrong_origin_suite_or_index(self):
        for opt, value in [("--origin", "Other"), ("--suite", "unstable"), ("--arch", "arm64"),
                           ("--component", "../main"), ("--component", "contrib"),
                           ("--keyring", self.base / "absent")]:
            with self.subTest(opt=opt):
                self.assertIn("error", self.run_cli(opt, value, "--deb", self.archive, expected=2))

    def test_release_dates(self):
        for options, reason in [({"date": self.now + timedelta(days=1)}, "future"),
                                ({"expiry": self.now - timedelta(seconds=60)}, "expired"),
                                ({"date": self.now - timedelta(days=3)}, "maximum age")]:
            self.index(**options)
            error = self.run_cli("--max-age-days", "2", "--deb", self.archive, expected=2)
            self.assertIn(reason, error["error"])

    def test_release_and_keyring(self):
        empty = self.base / "empty.gpg"
        empty.write_bytes(b"")
        result = self.run_cli("--keyring", empty, "--deb", self.archive, expected=2)
        self.assertIn("signature", result["error"])
        self.clear.write_bytes(self.clear.read_bytes().replace(b"stable", b"other"))
        self.assertIn("signature", self.run_cli("--deb", self.archive, human=True, expected=2))
        self.index(detached=True)
        self.raw.write_bytes(self.raw.read_bytes() + b"\n")
        self.assertIn("signature", self.run_cli("--deb", self.archive, expected=2)["error"])

    def test_modified_index(self):
        self.packages.write_bytes(self.data.replace(b"demo", b"edit"))
        self.assertIn("mismatch", self.run_cli("--deb", self.archive, expected=2)["error"])
        for count in [0, 2]:
            self.index(entries=count)
            self.assertIn("one signed", self.run_cli("--deb", self.archive, expected=2)["error"])

    def test_batch_and_renamed_archive(self):
        clone = self.base / "other.deb"
        clone.write_bytes(self.original)
        self.archive.write_bytes(bytes([self.original[0] ^ 1]) + self.original[1:])
        results = self.run_cli("--deb", clone, self.archive, expected=1)["results"]
        self.assertEqual([r["status"] for r in results], ["verified", "unverified"])
        missing = self.run_cli("--deb", self.base / "missing.deb", expected=1)
        self.assertEqual(missing["results"][0]["status"], "unverified")

    def test_installation_changes(self):
        with patch.object(verify, "installed", return_value=[self.pkg]):
            report = self.run_cli("cx-demo")
            self.assertEqual(report["results"][0]["files"], 2)
            self.known.write_text("edit")
            self.alias.unlink()
            self.alias.symlink_to("different")
            report = self.run_cli("--all", expected=1)["results"][0]
            self.assertEqual(report["status"], "mismatch")
            changed = {str(p.relative_to("/")) for p in (self.known, self.alias)}
            self.assertEqual(set(report["differences"]), changed)
            self.known.unlink()
            self.assertIn("differs or missing", self.run_cli("--all", human=True, expected=1))

    def test_symlink_instead_of_payload_and_absent_archive(self):
        with patch.object(verify, "installed", return_value=[self.pkg]):
            self.known.unlink()
            self.known.symlink_to(self.archive)
            result = self.run_cli("cx-demo", expected=1)["results"][0]
            self.assertEqual(result["differences"], [str(self.known.relative_to("/"))])
            self.known.unlink()
            self.archive.unlink()
            result = self.run_cli("cx-demo", expected=1)["results"][0]
            self.assertEqual(result["reason"], "no cached archive")

    def test_wrong_cache_never_reaches_unpacker(self):
        with patch.object(verify, "installed", return_value=[self.pkg]):
            changed = bytes([self.original[0] ^ 1]) + self.original[1:]
            for content in (b"short", changed):
                self.archive.write_bytes(content)
                with patch.object(verify, "compare_payload") as unpack:
                    result = self.run_cli("cx-demo", expected=1)["results"][0]
                unpack.assert_not_called()
                self.assertEqual(result["status"], "mismatch")
                self.assertNotIn("files", result)

    def test_incomplete_scan(self):
        keys = [self.pkg, ("elsewhere", "1", "arm64")]
        with patch.object(verify, "installed", return_value=keys):
            with patch.object(verify, "compare_payload", side_effect=OSError("cannot read")):
                rows = self.run_cli("--all", expected=1)["results"]
        self.assertEqual([row["status"] for row in rows], ["unverified", "unverified"])
        self.assertIn("cannot read", rows[0]["reason"])


if __name__ == "__main__":
    unittest.main()

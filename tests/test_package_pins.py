"""Offline regression tests, no root or APT required."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "package_pins.py"
SPEC = importlib.util.spec_from_file_location("package_pins", SCRIPT)
pins = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pins)


class PackagePinsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "cx-test.pref"
        self.manifest = self.root / "pins.json"

    def invoke(self, *args, ok=True):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pins.main(["--file", str(self.file), *map(str, args)])
        self.assertEqual(code, 0 if ok else 1, err.getvalue())
        return out.getvalue(), err.getvalue()

    def test_precedence(self):
        _, warning = self.invoke("add", "libc6@2.36-9+deb12u4")
        self.assertIn("security updates", warning)
        self.assertEqual(self.file.read_text(), pins.HEADER +
                         "\nPackage: libc6\nPin: version 2.36-9+deb12u4\nPin-Priority: 999\n"
                         "\nPackage: libc6\nPin: version *\nPin-Priority: -1\n")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o644)
        self.assertIn("1 pin", self.invoke("check")[0])

    def test_override_is_explicit(self):
        self.invoke("add", "postgresql@14.10")
        self.invoke("add", "postgresql@14.10")
        self.invoke("add", "postgresql@15.1", ok=False)
        self.assertEqual(self.invoke("list")[0], "postgresql@14.10\n")
        self.invoke("add", "postgresql@15.1", "--force")
        self.assertEqual(self.invoke("list")[0], "postgresql@15.1\n")
        self.invoke("remove", "postgresql")
        self.assertEqual(self.invoke("list")[0], "")
        self.invoke("remove", "postgresql", ok=False)

    def test_partial_version_and_export_round_trip(self):
        self.invoke("add", "python3@3.11.*")
        self.invoke("add", "g++@4:12.2.0-3~bpo1")
        self.assertEqual(self.invoke("list")[0], "g++@4:12.2.0-3~bpo1\npython3@3.11.*\n")
        self.manifest.write_text(self.invoke("export")[0])
        original = self.file.read_bytes()
        self.file.unlink()
        self.invoke("import", self.manifest)
        self.assertEqual(self.file.read_bytes(), original)

    def test_import_rejects_entire_conflicting_batch(self):
        self.invoke("add", "curl@8.1")
        original = self.file.read_bytes()
        self.manifest.write_text('{"wget":"1.2","curl":"8.2"}')
        self.invoke("import", self.manifest, ok=False)
        self.assertEqual(self.file.read_bytes(), original)
        self.invoke("import", self.manifest, "--force")
        self.assertEqual(json.loads(self.invoke("export")[0]), {"curl": "8.2", "wget": "1.2"})

    def test_invalid_manifest(self):
        for raw in ("{", "[]", "{}", '{"curl": 2}', '{"curl":"1","curl":"2"}'):
            with self.subTest(raw=raw):
                self.manifest.write_text(raw)
                self.invoke("import", self.manifest, "--force", ok=False)
                self.assertFalse(self.file.exists())

    def test_invalid_specs(self):
        for spec in ("Bad@1", "*@1", "abc@*", "x@2", "foo@", "foo", "foo@1.*.2",
                     "ok@1\nPin-Priority: 9999", "foo@1-", "foo@1-.*", "foo@2@3"):
            with self.subTest(spec=spec):
                self.invoke("add", spec, ok=False)
                self.assertFalse(self.file.exists())

    def test_preview(self):
        self.invoke("check", ok=False)
        text, _ = self.invoke("add", "curl@8.*", "--dry-run")
        self.assertFalse(self.file.exists())
        self.invoke("add", "curl@8.*")
        self.assertEqual(text, self.file.read_text())
        self.invoke("remove", "curl", "--dry-run")
        self.assertEqual(text, self.file.read_text())

    def test_foreign_file_and_symlink(self):
        self.file.write_text("Package: other\n")
        self.invoke("add", "curl@8", "--force", ok=False)
        self.assertEqual(self.file.read_text(), "Package: other\n")
        self.file.unlink()
        self.file.symlink_to(self.manifest)
        self.invoke("add", "curl@8", ok=False)
        self.assertFalse(self.manifest.exists())
        self.file = self.root / "pins.txt"
        self.invoke("add", "curl@8", ok=False)

    def test_failed_replace_leaves_original_intact(self):
        self.invoke("add", "curl@8")
        original = self.file.read_bytes()
        with patch.object(pins.os, "replace", side_effect=OSError("full")):
            self.invoke("add", "wget@2", ok=False)
        self.assertEqual(self.file.read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [self.file])


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: BUSL-1.1
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import stack_templates as stacks


class TemplateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "custom.yaml"
        self.runner = Mock()
        self.hardware = stacks.Hardware("aarch64", 4096, 3072)

    def cli(self, *args, expected=0):
        log = io.StringIO()
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            result = stacks.main(list(map(str, args)), detect=lambda: self.hardware, runner=self.runner)
        self.assertEqual(result, expected, log.getvalue())
        return log.getvalue()

    def test_builtins_are_valid_and_report_capacity(self):
        listing = self.cli("list")
        for name in ("lamp", "mean", "mern", "ml", "devops", "postgres"):
            self.assertIn(name + " [", listing)
        self.assertIn("ml [RAM requires", listing)
        self.assertIn("lamp [compatible]", listing)
        self.assertIn("apache2", self.cli("check", "lamp"))
        self.runner.assert_not_called()

    def test_create_share_and_install_at_exact_thresholds(self):
        self.cli("create", "custom", "git", "curl@8.0", "--arch", "aarch64",
                 "--ram", "4096", "--disk", "3072", "--output", self.file)
        self.cli("create", "other", "vim", "--output", self.file, expected=1)
        self.cli("install", self.file)
        self.runner.assert_called_once_with(["apt-get", "install", "git", "curl=8.0"], check=True)

    def test_all_hardware_mismatches_are_reported_before_installing(self):
        self.cli("create", "custom", "git", "--arch", "x86_64", "--ram", "5000",
                 "--disk", "4200", "--output", self.file)
        report = self.cli("install", self.file, expected=1)
        for text in ["x86_64", "RAM", "free disk"]:
            self.assertIn(text, report)
        self.runner.assert_not_called()

    def test_reject_bad_hardware_metadata(self):
        for rules in [[], {"min_ram_mib": True}, {"min_free_mib": -5}, {"architectures": "x86"},
                      {"architectures": [""]}, {"min_ram_mb": 42}]:
            with self.subTest(rules=rules):
                self.file.write_text(yaml.safe_dump({
                    "collection": "test", "version": "1.0.0", "packages": ["git"],
                    "configurations": {"hardware": rules},
                }))
                self.cli("install", self.file, expected=1)
        self.runner.assert_not_called()

    def test_reject_invalid_stacks_before_saving(self):
        for packages in [["vim", "vim@1"], ["npm-"], ["bad/name"], ["curl@*"]]:
            self.cli("create", "bad", *packages, "--output", self.file, expected=1)
            self.assertFalse(self.file.exists())
        self.file.write_text('collection: dev\nversion: "1.0.0"\npackages: [git]\ndependencies: [base]')
        self.cli("install", self.file, expected=1)
        self.runner.assert_not_called()

    def test_linux_memory_and_disk_units(self):
        with patch.object(Path, "read_text", return_value="MemTotal: 2097152 kB\n"), \
                patch.object(stacks.shutil, "disk_usage", return_value=Mock(free=9 * stacks.MIB)):
            machine = stacks.local_hardware()
            self.assertEqual((machine.ram_mib, machine.free_mib), (2048, 9))
        with patch.object(Path, "read_text", return_value="MemFree: 42 kB\n"):
            with self.assertRaises(stacks.CollectionError):
                stacks.local_hardware()


if __name__ == "__main__":
    unittest.main()

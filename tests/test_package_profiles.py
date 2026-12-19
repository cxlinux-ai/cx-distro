# SPDX-License-Identifier: BUSL-1.1
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import package_profiles as profiles


class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "profiles"
        self.runner = Mock()

    def cli(self, *args, expected=0):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            status = profiles.main(["--store", str(self.store), *map(str, args)], runner=self.runner)
        self.assertEqual(status, expected, output.getvalue())
        return output.getvalue()

    def test_versions_are_immutable_and_active_is_a_snapshot(self):
        self.assertEqual(self.cli("active"), "(none)\n")
        self.cli("create", "dev", "git", "g++")
        self.cli("switch", "dev")
        self.cli("create", "dev", "other", expected=1)
        self.cli("create", "dev", "git", "npm", "--version", "2.0.0")
        self.assertEqual(self.cli("active"), "dev@1.0.0\ngit g++\n")
        self.assertEqual(self.cli("list"), "dev@2.0.0\ndev@1.0.0\n")
        changes = self.cli("diff", "dev@1.0.0", "dev")
        self.assertEqual(changes, "dev@1.0.0 -> dev@2.0.0\n- g++\n+ npm\n")
        self.assertEqual(self.cli("switch", "dev"), changes)
        self.assertIn("dev@2.0.0", self.cli("active"))
        self.runner.assert_not_called()

    def test_installation_failure_does_not_advance_active_profile(self):
        self.cli("create", "dev", "nodejs")
        self.cli("create", "prod", "nginx@1.24", "curl")
        self.cli("switch", "dev")
        self.runner.side_effect = subprocess.CalledProcessError(1, "apt-get")
        self.cli("switch", "prod", "--install", expected=1)
        self.runner.assert_called_once_with(
            ["apt-get", "--no-remove", "install", "nginx=1.24", "curl"], check=True
        )
        self.assertIn("dev@1.0.0", self.cli("active"))
        self.runner.side_effect = None
        self.cli("switch", "prod", "--install")
        self.assertIn("prod@1.0.0", self.cli("active"))

    def test_cross_store_round_trip(self):
        self.cli("create", "base", "git", "--version", "1.1.0")
        file = self.root / "base.yaml"
        self.cli("export", "base", file)
        self.cli("export", "base", file, expected=1)
        self.store = self.root / "copy"
        self.cli("import", file)
        self.cli("switch", "base")
        self.assertEqual(self.cli("active"), "base@1.1.0\ngit\n")

    def test_bad_profiles_never_run_apt(self):
        for args in [("../bad", "git"), ("bad", "curl-"), ("bad", "git", "git@1"),
                     ("bad", "x=1"), ("bad", "file.deb/path"), ("bad", "git", "--version", "v1")]:
            with self.subTest(args=args):
                self.cli("create", *args, expected=1)
        self.cli("switch", "missing", "--install", expected=1)
        self.cli("create", "dev", "git")
        target = self.store / "dev" / "1.0.0.yaml"
        target.write_text(target.read_text().replace("git", "curl-"))
        self.cli("switch", "dev", "--install", expected=1)
        self.assertEqual(self.cli("active"), "(none)\n")
        self.runner.assert_not_called()

    def test_import_refuses_unbundled_dependencies(self):
        file = self.root / "bad.yaml"
        file.write_text('collection: dev\nversion: "1.0.0"\npackages: [git]\ndependencies: [other]\n')
        self.assertIn("flattened", self.cli("import", file, expected=1))

    def test_switch_preserves_snapshot_if_commit_fails(self):
        self.cli("create", "dev", "git")
        self.cli("switch", "dev")
        self.cli("create", "prod", "curl")
        with patch.object(Path, "replace", side_effect=OSError("write failed")):
            self.cli("switch", "prod", expected=1)
        self.assertIn("dev@1.0.0", self.cli("active"))
        self.assertEqual(list(self.store.glob("tmp*")), [])


if __name__ == "__main__":
    unittest.main()

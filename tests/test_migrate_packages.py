# SPDX-License-Identifier: BUSL-1.1
import contextlib
import io
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import collection_manager as cm
import migrate_packages as migrate

INDEX = """Package: server
Version: 2
Depends: missing-alternative | runtime (>= 2)

Package: runtime
Version: 2
Depends: core

Package: core
Version: 1

Package: editor
Version: 1
Provides: text-editor

Package: other
Version: 1
Conflicts: server

Package: broken
Version: 1
Depends: missing-lib
"""


class MigrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.index = self.root / "Packages"
        self.index.write_text(INDEX)
        self.output = self.root / "collection.yaml"
        self.ini = self.root / "old.ini"
        self.inventory = self.root / "packages.txt"

    def cli(self, source, text, *args):
        self.inventory.write_text(text)
        log = io.StringIO()
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            code = migrate.main([source, str(self.inventory), "--index", str(self.index), *args])
        return code, log.getvalue()

    def test_name_only_inventories_preview_without_writing(self):
        for source in ["apt", "rpm", "yum", "dnf", "pacman", "brew"]:
            with self.subTest(source=source):
                code, text = self.cli(source, "# comment\nserver\n\nserver\n")
                self.assertEqual(code, 0, text)
                self.assertIn("Source packages: 1", text)
                self.assertIn("Resolved set: core runtime server", text)
                self.assertFalse(self.output.exists())

    def test_dpkg_selections_preserve_hold_warning_and_skip_removals(self):
        code, text = self.cli("dpkg", "server\tinstall\neditor hold\nold purge\nother deinstall")
        self.assertEqual(code, 0, text)
        self.assertIn("Review hold on editor", text)
        self.assertIn("Collection packages: editor server", text)
        self.assertEqual(self.cli("dpkg", "server invalid")[0], 2)
        self.assertEqual(self.cli("dpkg", "old purge")[0], 2)

    def test_brew_translation_and_collection_round_trip(self):
        self.ini.write_text("[old]\nPort=8080\npattern=75%\nsecret=private\n")
        code, text = self.cli(
            "brew", "custom/tap/app@2\neditor", "--name", "desktop",
            "--map", "custom/tap/app@2=server,text-editor",
            "--ini", str(self.ini), "--setting", "old.Port=app.port",
            "--setting", "old.pattern=app.threshold", "--output", str(self.output),
        )
        self.assertEqual(code, 0, text)
        collection = cm.load_collection(self.output)
        self.assertEqual(collection.name, "desktop")
        self.assertEqual(collection.packages, ("editor", "server"))
        self.assertEqual(collection.configurations, {"app": {"port": "8080", "threshold": "75%"}})
        self.assertNotIn("private", self.output.read_text() + text)
        self.assertNotIn("8080", text)

    def test_incomplete_plans_do_not_create_partial_manifests(self):
        for packages, reason in [("server\nother", "Conflict:"), ("broken", "missing-lib"),
                                 ("unknown", "Missing: unknown")]:
            with self.subTest(packages=packages):
                code, log = self.cli("apt", packages, "--output", str(self.output))
                self.assertEqual(code, 1, log)
                self.assertIn(reason, log)
                self.assertFalse(self.output.exists())

    def test_partial_output_does_not_block_retry(self):
        real_open = Path.open

        class FailingStream(io.StringIO):
            def write(self, data):
                raise OSError("disk full")

        def failing_open(path, mode="r", **kwargs):
            if mode == "x":
                path.write_text("partial")
                return FailingStream()
            return real_open(path, mode, **kwargs)

        with patch.object(Path, "open", failing_open):
            self.assertEqual(self.cli("apt", "editor", "--output", str(self.output))[0], 2)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.cli("apt", "editor", "--output", str(self.output))[0], 0)

    def test_existing_output_is_preserved(self):
        self.output.write_text("keep")
        self.assertEqual(self.cli("apt", "editor", "--output", str(self.output))[0], 2)
        self.assertEqual(self.output.read_text(), "keep")

    def test_explicit_name_mapping_required(self):
        for inventory in ["bad entry", "--option", "python@3", "name:amd64", "unsafe;"]:
            self.assertEqual(self.cli("apt", inventory)[0], 2)
        for flags in [("--map", "server"), ("--map", "not-installed=server"),
                      ("--map", "server=core", "--map", "server=other"),
                      ("--map", "server=-invalid"), ("--name", "../dir"), ("--version", "dev")]:
            self.assertEqual(self.cli("apt", "server", *flags)[0], 2)
        self.assertEqual(self.cli("apt", "name:amd64", "--map", "name:amd64=server")[0], 0)

    def test_settings_are_explicit(self):
        self.ini.write_text("[DEFAULT]\ntoken=private\n[app]\nx=1\ny=2")
        for rules in [[], ["missing=bad"], ["app.token=app.token"],
                      ["app.x=new.x", "app.y=new.x"]]:
            args = ["--ini", str(self.ini)]
            for rule in rules:
                args.extend(["--setting", rule])
            self.assertEqual(self.cli("apt", "editor", *args)[0], 2)

    def test_malformed_ini_does_not_echo_contents(self):
        self.ini.write_text("secret=private")
        code, log = self.cli("apt", "editor", "--ini", str(self.ini), "--setting", "app.a=app.b")
        self.assertEqual(code, 2)
        self.assertNotIn("private", log)

    def test_invalid_virtual_provider_is_rejected(self):
        self.index.write_text("Package: -bad\nVersion: 1\nProvides: virtual\n")
        self.assertEqual(self.cli("apt", "virtual")[0], 2)


if __name__ == "__main__":
    unittest.main()

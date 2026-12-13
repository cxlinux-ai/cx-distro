# SPDX-License-Identifier: BUSL-1.1
import contextlib
import gzip
import io
import json
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "apt/scripts/package-changelog.py"
main = runpy.run_path(str(SCRIPT))["main"]

LOG = """Reading package lists...
demo (1:1.0-10) trixie; urgency=high

  * Fix CVE-2026-12345
    Includes a regression test.

 -- Team <team@example.org>  Sun,  9 May 2021 12:00:00 +0000

demo (1:1.0-2) trixie-security; urgency=high

  * Backport patch.

 -- Team <team@example.org>  Sat,  8 May 2021 12:00:00 +0000

demo (1:1.0~rc1-1) unstable; urgency=low

  * Security sandbox feature.

 -- Team <team@example.org>  Fri,  7 May 2021 12:00:00 +0000

demo (9.0-1) unstable; urgency=low

  * Initial release.

 -- Team <team@example.org>  Thu,  6 May 2021 12:00:00 +0000
"""


class ChangelogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "changelog"
        self.path.write_text(LOG)

    def cli(self, *argv, expected=0):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            status = main(list(map(str, argv)))
        self.assertEqual(status, expected, stream.getvalue())
        return stream.getvalue()

    def test_repository_default(self):
        result = self.cli("cx-core")
        self.assertIn("cx-core 0.1.0-1", result)
        self.assertNotIn("[security]", result)

    def test_security_export_and_multiline_body(self):
        entries = json.loads(self.cli("demo", "--file", self.path, "--security", "--json"))
        self.assertEqual([entry["version"] for entry in entries], ["1:1.0-10", "1:1.0-2"])
        self.assertEqual(entries[0]["date"], "Sun,  9 May 2021 12:00:00 +0000")
        self.assertIn("\n    Includes", entries[0]["changes"])
        self.assertIn("[security] demo", self.cli("demo", "--file", self.path, "--search", "cve-"))

    def test_debian_version_bounds(self):
        def versions(old, new):
            result = self.cli("demo", "--file", self.path, "--compare", old, new, "--json")
            return [entry["version"] for entry in json.loads(result)]

        self.assertEqual(versions("9.0-1", "1:1.0-2"), ["1:1.0-2", "1:1.0~rc1-1"])
        self.assertEqual(versions("1:1.0-2", "1:1.0-10"), ["1:1.0-10"])
        self.assertEqual(versions("1", "2"), [])
        self.cli("demo", "--file", self.path, "--compare", "2", "1", expected=1)

    def test_compressed_file_and_empty_filter(self):
        path = self.path.with_suffix(".gz")
        path.write_bytes(gzip.compress(LOG.encode()))
        self.assertIn("Initial release", self.cli("demo", "--file", path, "--search", "INITIAL"))
        self.assertIn("No matching", self.cli("demo", "--file", path, "--search", "none"))

    def test_malformed_input_fails_without_partial_json(self):
        for text in ("", LOG + "demo (2) test; urgency=low", LOG.replace(" -- Team", "Team")):
            self.path.write_text(text)
            result = self.cli("demo", "--file", self.path, "--json", expected=1)
            self.assertNotIn('"version"', result)

    def test_apt_is_explicit(self):
        with patch("subprocess.run") as run:
            run.return_value.stdout = LOG
            self.cli("demo", "--file", self.path)
            run.assert_not_called()
            self.cli("demo", "--apt")
            self.assertEqual(run.call_args.args[0], ["apt-get", "changelog", "demo"])
            run.side_effect = subprocess.TimeoutExpired("apt-get", 60)
            self.cli("demo", "--apt", expected=1)
            with self.assertRaises(SystemExit):
                self.cli("../demo", "--apt")
            self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()

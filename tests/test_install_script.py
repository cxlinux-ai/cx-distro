# SPDX-License-Identifier: BUSL-1.1
import gzip
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import install_script as scripts


HISTORY = """Start-Date: 2026-04-05  12:32:00
Commandline: apt install /some/local/path
Install: libexample:amd64 (1.0, automatic), demo:amd64 (1:2.0+dfsg-1), old:arm64 (2)
End-Date: 2026-04-05  12:33:00

Start-Date: 2026-04-06  12:00:00
Remove: old:arm64 (2)
Upgrade: demo:amd64 (1:2.0+dfsg-1, 1:2.1)
End-Date: 2026-04-06  12:01:00
"""


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.history = self.root / "history.log"
        self.history.write_text(HISTORY)
        self.output = self.root / "demo.sh"

    def test_replay_uses_requested_packages_only(self):
        self.assertEqual(scripts.history_roots(HISTORY), ["demo:amd64"])
        self.assertEqual(scripts.main(["--history", str(self.history), str(self.output)]), 0)
        content = self.output.read_text()
        self.assertIn("packages=(demo:amd64)", content)
        self.assertNotIn("local/path", content)
        self.assertNotIn("libexample", content)

    def test_skip_failed_incomplete_and_purged_entries(self):
        text = HISTORY + """
Start-Date: 2026-04-07
Install: missed (1)
Error: could not install
End-Date: 2026-04-07
Start-Date: 2026-04-08
Purge: demo:amd64 (2)
Install: git (1), curl (2)
End-Date: 2026-04-08
Start-Date: 2026-04-09
Install: incomplete (3)
"""
        self.assertEqual(scripts.history_roots(text), ["curl", "git"])

    def test_replay_across_rotation_preserves_architecture(self):
        rotated = self.root / "history.log.1.gz"
        with gzip.open(rotated, "wt", encoding="utf-8") as stream:
            stream.write(HISTORY)
        self.history.write_text(
            "Start-Date: 2026-04-09\nRemove: demo:amd64 (2)\n"
            "Install: demo:arm64 (3), curl:amd64 (7.5)\nEnd-Date: 2026-04-09\n"
        )
        args = ["--history", str(rotated), "--history", str(self.history), str(self.output)]
        self.assertEqual(scripts.main(args), 0)
        self.assertIn("packages=(curl:amd64 demo:arm64)", self.output.read_text())

    def test_corrupt_history_is_not_a_partial_replay(self):
        rotated = self.root / "history.log.1.gz"
        rotated.write_bytes(gzip.compress(HISTORY.encode())[:-6])
        with redirect_stderr(io.StringIO()):
            self.assertEqual(scripts.main(["--history", str(rotated), str(self.output)]), 1)
        self.assertFalse(self.output.exists())

    def test_invalid_plan_does_not_write_or_overwrite(self):
        with redirect_stderr(io.StringIO()):
            self.history.write_text("Start-Date: 1\nInstall: bad input\nEnd-Date: 2\n")
            self.assertEqual(scripts.main(["--history", str(self.history), str(self.output)]), 1)
            self.assertFalse(self.output.exists())
            self.history.write_text(HISTORY)
            self.output.write_text("keep me")
            self.assertEqual(scripts.main(["--history", str(self.history), str(self.output)]), 1)
            self.assertEqual(self.output.read_text(), "keep me")

    def test_reject_empty_or_non_package_arguments(self):
        for packages in ([], ["-o"], ["./local"], ["a;exit"], ["curl-"], ["curl", "--purge"]):
            with self.subTest(packages=packages), self.assertRaises(ValueError):
                scripts.render(packages, "bash")

    def test_collection_dependencies_versions_and_template(self):
        for name, packages, dependencies in (("base", "[curl]", "[]"), ("ui", "[git@2.3]", "[base]")):
            folder = self.root / name
            folder.mkdir()
            (folder / "1.0.0.yaml").write_text(
                f"collection: {name}\nversion: 1.0.0\npackages: {packages}\ndependencies: {dependencies}\n"
            )
        template = self.root / "sample.tmpl"
        template.write_text("# team setup\n{{install}}\n")
        self.assertEqual(scripts.main(["--collection", "ui", "--store", str(self.root),
                                       "--template", str(template), str(self.output)]), 0)
        script = self.output.read_text()
        self.assertIn("# team setup\nset -euo pipefail", script)
        self.assertIn("packages=(curl git=2.3)", script)

    def test_template_requires_one_complete_marker(self):
        for template in ("# no marker", "echo {{install}}", "{{install}}\n{{install}}"):
            with self.assertRaises(ValueError):
                scripts.render(["git"], "bash", template)
        with self.assertRaises(ValueError):
            scripts.render(["git"], "powershell", "'@\n{{install}}")

    def test_wrappers_embed_the_same_plan(self):
        bash = scripts.render(["git"], "bash").split("\n", 1)[1]
        ps = scripts.render(["git"], "powershell")
        self.assertIn(bash + "'@", ps)
        self.assertIn("exit $LASTEXITCODE", ps)
        play = yaml.safe_load(scripts.render(["git"], "ansible"))[0]
        args = play["tasks"][0]["ansible.builtin.command"]["argv"]
        self.assertEqual(args[2], bash)
        self.assertIn("default(false)", args[-1])


@unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "requires Bash")
class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="test archives ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.calls = self.root / "calls"
        self.script = self.root / "setup.sh"
        self.script.write_text(scripts.render(["demo:amd64"], "bash"))
        apt = self.root / "apt-get"
        apt.write_text("""#!/bin/bash
echo "$*" >> "$CALLS"
case " $* " in
    *' --simulate '*) exit "$SIMULATION" ;;
    *' --print-uris '*) echo "$MISSING" ;;
esac
""")
        apt.chmod(0o755)

    def replay(self, *args, missing="", simulation=0, expected=0):
        env = dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}", CALLS=str(self.calls),
                   MISSING=missing, SIMULATION=str(simulation))
        result = subprocess.run(["bash", str(self.script), *args], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stderr)
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_preview_is_default_and_repeatable(self):
        first = self.replay()
        self.assertEqual(len(first), 1)
        self.assertIn("--simulate install demo:amd64", first[0])
        self.assertEqual(self.replay("--test"), first * 2)

    def test_missing_dependency_prevents_install(self):
        calls = self.replay("--offline", str(self.root), "--apply", missing="libdemo.deb", expected=1)
        self.assertEqual(len(calls), 2)
        self.assertIn("--print-uris", calls[-1])

    def test_offline_apply_uses_cache_and_no_download(self):
        calls = self.replay("--apply", "--offline", str(self.root))
        self.assertEqual(len(calls), 3)
        self.assertIn("--no-download -y install demo:amd64", calls[-1])
        for call in calls:
            self.assertIn("Dir::Cache::archives=", call)
            self.assertIn("--no-remove --no-upgrade", call)

    def test_failed_resolution_stops_before_apply(self):
        self.assertEqual(len(self.replay("--apply", simulation=100, expected=100)), 1)

    def test_stage_only_downloads(self):
        calls = self.replay("--stage", str(self.root))
        self.assertEqual(len(calls), 1)
        self.assertIn("--download-only", calls[0])

    def test_invalid_options_never_call_apt(self):
        for args in (("--offline",), ("--offline", "/no-such-directory"),
                     ("--apply", "--test"), ("--apply", "--stage", str(self.root)),
                     ("--offline", str(self.root), "--stage", str(self.root)), ("--other",)):
            self.assertEqual(self.replay(*args, expected=2), [])


if __name__ == "__main__":
    unittest.main()

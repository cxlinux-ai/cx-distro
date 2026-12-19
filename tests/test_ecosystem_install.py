# SPDX-License-Identifier: BUSL-1.1
import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, call

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ecosystem_install import main


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.run = Mock()
        self.which = Mock(side_effect=lambda name: name)

    def cli(self, *args, expected=0):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            status = main(list(args), runner=self.run, which=self.which)
        self.assertEqual(status, expected, output.getvalue())
        return output.getvalue()

    def test_preview_does_not_require_toolchains(self):
        output = self.cli("npm:@scope/pkg", "pip:PyYAML", "gem:rails", "cargo:ripgrep",
                          "go:golang.org/x/tools/cmd/stringer")
        self.assertIn("npm install -- @scope/pkg", output)
        self.assertIn("-m pip install PyYAML", output)
        self.assertIn("gem install rails", output)
        self.assertIn("cargo install ripgrep", output)
        self.assertIn("go install golang.org/x/tools/cmd/stringer@latest", output)
        self.which.assert_not_called()
        self.run.assert_not_called()

    def test_mixed_versioned_plan(self):
        self.cli("--apply", "npm:@scope/pkg@1.0.0", "pip:example.pkg@1.1.0",
                 "gem:my_gem@2.1", "cargo:ripgrep@14.1.1", "go:example.org/team/tool@v1.2.3")
        self.assertEqual(self.run.call_args_list, [
            call([sys.executable, "-m", "pip", "--version"], check=True),
            call(["npm", "install", "--", "@scope/pkg@1.0.0"], check=True),
            call([sys.executable, "-m", "pip", "install", "example.pkg==1.1.0"], check=True),
            call(["gem", "install", "my_gem", "--version", "2.1"], check=True),
            call(["cargo", "install", "ripgrep", "--version", "=14.1.1"], check=True),
            call(["go", "install", "example.org/team/tool@v1.2.3"], check=True),
        ])

    def test_validate_all_inputs_before_installing(self):
        for bad in ["", "deb:curl", "npm:--global", "npm:@scope", "npm:org/repo",
                    "gem:./test.gem", "go:example.org/../tool", "go:x.test/app@1.0",
                    "pip:git+https://example.org/x", "pip:two words", "cargo:app@",
                    "gem:a@1;echo", "npm:app@latest"]:
            with self.subTest(spec=bad):
                self.cli("--apply", "npm:express", bad, expected=2)
        self.run.assert_not_called()

    def test_missing_last_tool_prevents_first_install(self):
        self.which.side_effect = ["npm", None]
        text = self.cli("--apply", "npm:express", "cargo:rg", expected=2)
        self.assertIn("Missing executable: cargo", text)
        self.run.assert_not_called()

    def test_unavailable_pip_prevents_first_install(self):
        self.run.side_effect = subprocess.CalledProcessError(1, "pip")
        self.cli("--apply", "npm:express", "pip:wheel", expected=2)
        self.assertEqual(self.run.call_count, 1)

    def test_failure_stops_plan(self):
        self.run.side_effect = [None, OSError("unavailable")]
        text = self.cli("--apply", "npm:express", "gem:rails", "cargo:rg", expected=1)
        self.assertIn("Failed to install gem:rails", text)
        self.assertEqual(self.run.call_count, 2)


if __name__ == "__main__":
    unittest.main()

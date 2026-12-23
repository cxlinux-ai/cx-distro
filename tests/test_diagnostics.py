# SPDX-License-Identifier: BUSL-1.1
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import diagnostics as diag


class DiagnosticsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.url = "https://reports.example.org/events"
        env = patch.dict(os.environ, HOME=tmp.name, CX_TELEMETRY_URL=self.url)
        env.start()
        self.addCleanup(env.stop)
        send = patch("diagnostics.post")
        self.send = send.start()
        self.addCleanup(send.stop)

    def cli(self, *args, interactive=False, answer=""):
        out = io.StringIO()
        with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out), \
                patch("sys.stdin.isatty", return_value=interactive), \
                patch.object(out, "isatty", return_value=interactive), \
                patch("builtins.input", return_value=answer) as prompt:
            status = diag.main(list(args))
        return status, out.getvalue(), prompt.called

    def test_disabled_in_scripts_and_no_consent_from_piped_input(self):
        code, _, asked = self.cli("install", "invalid", answer="yes")
        self.assertEqual((code, asked), (2, False))
        self.send.assert_not_called()
        self.assertFalse(diag.setting().exists())
        self.assertFalse(diag.history().exists())

    def test_first_interactive_run_defaults_no_and_remembers_it(self):
        result = self.cli("install", "invalid", interactive=True)
        self.assertTrue(result[2])
        self.assertIn(self.url, result[1])
        self.assertFalse(self.cli("install", "invalid", interactive=True)[2])
        self.send.assert_not_called()

    def test_interactive_yes_does_not_report_success(self):
        self.assertEqual(self.cli("install", "pip:wheel", interactive=True, answer="y")[0], 0)
        self.send.assert_not_called()
        self.assertEqual(self.cli("install", "invalid")[0], 2)
        self.send.assert_called_once()

    def test_revoke_and_change_receiver(self):
        self.assertEqual(self.cli("config", "telemetry", "on")[0], 0)
        self.assertIn("enabled", self.cli("config", "telemetry", "status")[1])
        with patch.dict(os.environ, CX_TELEMETRY_URL="https://other.example.org/log"):
            self.cli("install", "invalid")
            self.assertIn("disabled", self.cli("config", "telemetry", "status")[1])
        self.assertEqual(self.cli("config", "telemetry", "off")[0], 0)
        self.cli("install", "invalid")
        self.send.assert_not_called()

    def test_log_matches_wire_and_contains_no_arguments_or_traceback_text(self):
        self.cli("config", "telemetry", "on")
        private = "pip:demo-private@/home/tester/SECRET?token=abc123"
        self.assertEqual(self.cli("install", private)[0], 2)
        self.send.assert_called_once()
        receiver, payload = self.send.call_args.args
        self.assertEqual(receiver, self.url)
        self.assertEqual(diag.history().read_bytes(), payload + b"\n")
        self.assertEqual(diag.history().stat().st_mode & 0o077, 0)
        for token in (b"demo-private", b"tester", b"SECRET", b"abc123", b"/", b"pip:"):
            self.assertNotIn(token, payload)
        event = json.loads(payload)
        self.assertEqual(event["error"], "ValueError")
        self.assertIn("install_command", event["stack"])
        self.assertEqual(event["stage"], "parse")

    def test_manager_failure_preserves_exit_status(self):
        self.cli("config", "telemetry", "on")
        failure = subprocess.CalledProcessError(23, ["npm", "install", "private"])
        with patch("ecosystem_install.shutil.which", return_value="npm"), \
                patch("ecosystem_install.subprocess.run", side_effect=failure):
            result = self.cli("install", "npm:private", "--apply")
        self.assertEqual(result[0], 1)
        self.assertNotIn(b"private", self.send.call_args.args[1])

    def test_fail_closed_when_log_unwritable_or_consent_malformed(self):
        self.cli("config", "telemetry", "on")
        diag.history().mkdir(parents=True)
        self.assertEqual(self.cli("install", "invalid")[0], 2)
        diag.history().rmdir()
        diag.setting().write_bytes(b"\xff")
        self.assertEqual(self.cli("install", "invalid")[0], 2)
        self.send.assert_not_called()

    def test_receiver_failure_cannot_change_result_or_leak_error(self):
        self.cli("config", "telemetry", "on")
        self.send.side_effect = TimeoutError("private endpoint information")
        code, output, _ = self.cli("install", "invalid")
        self.assertEqual(code, 2)
        self.assertNotIn("private endpoint", output)
        self.assertEqual(len(diag.history().read_text().splitlines()), 1)
        self.send.assert_called_once()

    def test_unconfigured_or_invalid_target_cannot_enable(self):
        for url in ("", "http://example.org", "https://user:pass@host/log",
                    "https://example.org/?token=abc", "https://example.org:99999/"):
            with self.subTest(url=url), patch.dict(os.environ, CX_TELEMETRY_URL=url):
                self.assertNotEqual(self.cli("config", "telemetry", "on")[0], 0)
                self.assertFalse(self.cli("install", "invalid", interactive=True)[2])
        self.send.assert_not_called()

    def test_missing_manager_and_pip_preflight(self):
        self.cli("config", "telemetry", "on")
        with patch("ecosystem_install.shutil.which", return_value=None):
            self.assertEqual(self.cli("install", "npm:private", "--apply")[0], 2)
        with patch("ecosystem_install.shutil.which", return_value="python3"), \
                patch("ecosystem_install.subprocess.run", side_effect=OSError("secret")):
            self.assertEqual(self.cli("install", "pip:private", "--apply")[0], 2)
        events = [json.loads(c.args[1]) for c in self.send.call_args_list]
        self.assertEqual([e["stage"] for e in events], ["manager", "preflight"])
        self.assertNotIn("secret", diag.history().read_text())

    def test_cannot_record_choice(self):
        with patch("diagnostics.save", side_effect=OSError()):
            self.assertEqual(self.cli("config", "telemetry", "on")[0], 1)
            self.assertEqual(self.cli("install", "invalid", interactive=True, answer="yes")[0], 2)
        self.send.assert_not_called()

    def test_does_not_forward_host_suffix_or_custom_error_class(self):
        class UserSpecificName(Exception):
            pass
        with patch("platform.release", return_value="6.6.1-private"), \
                patch("platform.machine", return_value="private-device"):
            data = diag.event("install", UserSpecificName("sensitive"))
        self.assertEqual((data["linux"], data["cpu"], data["error"]), ("6.6", "other", "Other"))


class TransportTest(unittest.TestCase):
    @patch("http.client.HTTPSConnection")
    def test_success_and_redirect(self, connect):
        conn = connect.return_value
        conn.getresponse.return_value.status = 204
        diag.post("https://reports.example.org:9443/events", b"{}")
        connect.assert_called_once_with("reports.example.org", 9443, timeout=2)
        conn.request.assert_called_once_with("POST", "/events", b"{}", {"Content-Type": "application/json"})
        conn.close.assert_called_once()
        conn.getresponse.return_value.status = 302
        with self.assertRaises(OSError):
            diag.post("https://reports.example.org", b"{}")
        self.assertEqual(conn.request.call_count, 2)
        self.assertEqual(conn.close.call_count, 2)

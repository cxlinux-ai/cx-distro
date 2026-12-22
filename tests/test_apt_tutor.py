# SPDX-License-Identifier: BUSL-1.1
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import apt_tutor as tutor


class TutorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "progress"

    def run_cli(self, *args, answers=()):
        output = io.StringIO()
        with patch("builtins.input", side_effect=[*answers, EOFError]), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = tutor.main([*args, "--state-dir", str(self.state)])
        return result, output.getvalue()

    def test_guided_session_and_resume(self):
        rc, out = self.run_cli("docker", answers=["", "", "", "2", "q"])
        self.assertEqual(rc, 0)
        self.assertIn("docker.io", out)
        self.assertIn("apt-get -s install docker.io", out)
        self.assertIn("3/3", out)
        self.assertIn("3/3", self.run_cli("docker.io")[1])
        self.assertIn("0/3", self.run_cli("git")[1])
        self.assertIn("0/3", self.run_cli("docker", "--reset")[1])

    def test_failed_practice_needs_retry(self):
        _, out = self.run_cli("git", answers=["3", "1", "q"])
        self.assertIn("Try again", out)
        self.assertIn("0/3", self.run_cli("git")[1])

    def test_repeat_step_does_not_advance_progress(self):
        _, out = self.run_cli("git", answers=["2", "2", "unknown"])
        self.assertIn("1/3", out)
        self.assertNotIn("2/3", out)
        self.assertIn("Choose", out)

    def test_qa_and_example_followup_do_not_save_chat(self):
        _, out = self.run_cli("docker", answers=["4", "How is this different from a VM?", "Show an example", "", "q"])
        self.assertIn("kernel", out)
        self.assertIn("docker run", out)
        self.assertFalse(self.state.exists())

    @patch("apt_tutor.http.client.HTTPConnection")
    @patch("apt_tutor.subprocess.run")
    def test_default_is_offline_and_does_not_execute_commands(self, run, connection):
        rc, out = self.run_cli("git", "--no-save", answers=["1", "2", "4", "how to start?", ""])
        self.assertEqual(rc, 0)
        self.assertIn("git init", out)
        self.assertIn("version control", out)
        self.assertFalse(self.state.exists())
        run.assert_not_called()
        connection.assert_not_called()

    @patch("apt_tutor.subprocess.run")
    def test_generic_apt_package_uses_only_local_metadata(self, run):
        run.return_value.stdout = "Package: tree\nDescription-en: list directories\n more\nDescription: older version\n"
        rc, out = self.run_cli("tree", answers=["1", "2", "q"])
        self.assertEqual(rc, 0)
        self.assertIn("list directories", out)
        self.assertIn("apt-cache policy tree", out)
        self.assertNotIn("older version", out)
        self.assertEqual(run.call_args.args[0], ["apt-cache", "show", "tree"])

    @patch("apt_tutor.subprocess.run")
    def test_missing_or_unknown_package(self, run):
        for error in (OSError(), subprocess.TimeoutExpired("apt-cache", 5)):
            run.side_effect = error
            self.assertEqual(self.run_cli("nosuchpkg")[0], 1)
        run.side_effect = None
        run.return_value.stdout = ""
        self.assertEqual(self.run_cli("nosuchpkg")[0], 1)

    @patch("apt_tutor.subprocess.run")
    def test_invalid_input_stops_before_apt(self, run):
        for arg in ("../out", "a;b", "-o=x", "x y", "a\nb"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                tutor.main(["--", arg])
        run.assert_not_called()

    @patch("apt_tutor.http.client.HTTPConnection")
    def test_model_receives_lesson_and_one_followup(self, connection):
        client = connection.return_value
        reply = client.getresponse.return_value
        reply.status = 200
        reply.read.return_value = b'{"choices":[{"message":{"content":"Model\\u001b[31m answer"}}]}'
        _, out = self.run_cli("docker", "--model", "local", "--port", "8181",
                              answers=["1", "4", "What is a layer?", "How is it reused?", ""])
        self.assertEqual(connection.call_args.args[:2], ("127.0.0.1", 8181))
        self.assertEqual(client.close.call_count, 3)
        self.assertIn("Model", out)
        self.assertNotIn("\x1b", out)
        method, url, body, *_ = client.request.call_args.args
        self.assertEqual((method, url), ("POST", "/v1/chat/completions"))
        payload = json.loads(body)
        self.assertEqual(payload["model"], "local")
        self.assertIn("docker.io", payload["messages"][0]["content"])
        self.assertEqual(payload["messages"][1]["content"], "What is a layer?")
        self.assertEqual(payload["messages"][-1]["content"], "How is it reused?")
        self.assertNotIn("layer", (self.state / "docker.io.json").read_text())

    @patch("apt_tutor.http.client.HTTPConnection")
    def test_model_failure_uses_local_answer(self, connection):
        client = connection.return_value
        reply = client.getresponse.return_value
        for status, body in [(503, b""), (200, b"{}"), (200, b"<html>"), (200, b"x" * 65537)]:
            reply.status, reply.read.return_value = status, body
            _, out = self.run_cli("docker", "--model", "test", "--ask", "What is a layer?")
            self.assertIn("kernel", out)
            self.assertIn("unavailable", out)
        client.request.side_effect = ConnectionRefusedError()
        self.assertIn("kernel", self.run_cli("docker", "--model", "test", "--ask", "What is a layer?")[1])
        self.assertFalse(self.state.exists())

    @patch("apt_tutor.http.client.HTTPConnection")
    def test_reference_answers_take_priority_over_a_local_model(self, connection):
        _, out = self.run_cli("docker", "--model", "test",
                              answers=["4", "containers vs VMs?", "Show an example",
                                       "what is --rm?", "What is an image?", "", "q"])
        connection.assert_not_called()
        self.assertIn("guest kernel", out)
        self.assertIn("host kernel", out)
        self.assertIn("filesystem", out)
        self.assertEqual(out.count("after it exits"), 2)

    @patch("apt_tutor.subprocess.run")
    def test_interpret_local_versions_without_sending_them_to_a_model(self, run):
        for a, b, hint in [("(none)", "1", "Not installed"), ("1", "1", "matches"),
                           ("1", "(none)", "No candidate"), ("2", "1", "downgrades")]:
            run.return_value.stdout = f"git:\n  Installed: {a}\n  Candidate: {b}\n"
            self.assertIn(hint, self.run_cli("git", answers=["5", "q"])[1])
            self.assertEqual(run.call_args.args[0], ["apt-cache", "policy", "git"])
            self.assertEqual(run.call_args.kwargs["env"]["LC_ALL"], "C")
        run.side_effect = OSError()
        self.assertIn("No APT", tutor.inspect_versions("git"))

    def test_unreadable_progress_and_unwritable_path(self):
        self.state.mkdir()
        path = self.state / "git.json"
        path.write_text("{")
        self.assertIn("0/3", self.run_cli("git")[1])
        path.unlink()
        self.state.rmdir()
        self.state.touch()
        rc, out = self.run_cli("git", answers=["1", "q"])
        self.assertEqual(rc, 0)
        self.assertIn("not saved", out)


if __name__ == "__main__":
    unittest.main()

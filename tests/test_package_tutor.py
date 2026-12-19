# SPDX-License-Identifier: BUSL-1.1
"""Offline tests for the interactive package tutor."""

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import package_tutor as tutor  # noqa: E402


def reply(answer, card="OTHER"):
    content = json.dumps({"card": card, "answer": answer})
    return json.dumps({"choices": [{"message": {"content": content}}]}).encode()


class TutorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        env = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state)})
        env.start()
        self.addCleanup(env.stop)

    def run_cli(self, args, entries=(), expected=0):
        stream = io.StringIO()
        with patch("builtins.input", side_effect=[*entries, EOFError()]), \
                contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            self.assertEqual(tutor.main(args), expected, stream.getvalue())
        return stream.getvalue()

    def test_offline_lesson_does_not_run_examples_or_contact_a_model(self):
        with patch.object(tutor, "HTTPConnection") as conn, patch.object(tutor.subprocess, "run") as run:
            out = self.run_cli(["docker"], ["1", "2", "4", "q"])
        conn.assert_not_called()
        run.assert_not_called()
        self.assertIn("host kernel", out)
        self.assertIn("apt-get --simulate --no-remove install docker.io", out)
        self.assertIn("docker --version", out)
        self.assertIn("--model", out)

    def test_resume_across_aliases_grade_retries_and_keep_best(self):
        out = self.run_cli(["docker"], ["1", "2", "3", "z", "b", "a", "q"])
        self.assertIn("Score: 2/2", out)
        self.assertIn("3/3 steps", out)
        out = self.run_cli(["docker.io"], ["3", "a", "b", "q"])
        self.assertIn("Score: 0/2", out)
        self.assertIn("best 2/2", out)
        self.assertIn("attempts 2", out)
        self.assertIn("0/3 steps", self.run_cli(["git"]))

    def test_interrupt_during_exercise_never_claims_completion(self):
        for stop in (EOFError(), KeyboardInterrupt()):
            self.run_cli(["git"], ["3", "a", stop])
            self.assertIn("attempts 0", self.run_cli(["git"]))

    def test_practice_feedback_and_hint_for_unknown_option(self):
        out = self.run_cli(["git"], ["nonsense", "3", "b", "a", "q"])
        self.assertIn("Choose", out)
        self.assertIn("Review", out)
        self.assertIn("Score: 1/2", out)
        self.assertIn("0/3 steps", out)

    def test_enter_follows_unfinished_steps_then_exits(self):
        self.run_cli(["docker"], ["1", "q"])
        out = self.run_cli(["docker"], ["", "", "b", "a", ""])
        self.assertIn("docker --version", out)
        self.assertIn("3/3 steps", out)
        self.assertNotIn("Each virtual machine", out.split("docker --version")[0])

    def test_private_session(self):
        out = self.run_cli(["nginx", "--no-save"], ["1", "2", "3", "a", "a"])
        self.assertIn("nginx -v", out)
        self.assertIn("3/3 steps", out)
        self.assertFalse(list(self.state.iterdir()))

    def test_examples_for_python(self):
        out = self.run_cli(["python3"], ["1", "2"])
        self.assertIn("venv", out)
        self.assertIn("python3 --version", out)

    def test_invalid_input_is_rejected_before_side_effects(self):
        for args in [["../etc"], ["a|b"], ["-o"], ["git;id"], ["git", "--port", "65536"],
                     ["git", "--model", ""], ["git", "--model", "x\n"]]:
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.run_cli(args)
        self.assertFalse(list(self.state.iterdir()))

    def test_general_lesson_uses_local_apt_metadata_without_a_shell(self):
        record = "Package: ripgrep\nDescription-md5: 123\nDescription-en: Quickly search text\n More details\n"
        with patch.object(tutor.subprocess, "run", return_value=Mock(stdout=record)) as run:
            out = self.run_cli(["ripgrep"], ["1", "2", "3", "b", "a"])
        self.assertEqual(run.call_args.args[0], ["apt-cache", "show", "--no-all-versions", "--", "ripgrep"])
        self.assertFalse(run.call_args.kwargs.get("shell"))
        self.assertIn("Quickly search text", out)
        self.assertIn("dpkg-query", out)
        self.assertIn("Score: 2/2", out)

    def test_no_lesson_for_unavailable_or_unrelated_metadata(self):
        for reply in (FileNotFoundError(), tutor.subprocess.TimeoutExpired("apt-cache", 5),
                      Mock(stdout="Package: missing\nDescription-md5: abc\n"), Mock(stdout=""),
                      Mock(stdout="Package: other\nDescription: Wrong\n")):
            with patch.object(tutor.subprocess, "run", side_effect=[reply]):
                self.assertIn("APT", self.run_cli(["missing"], expected=1))
        self.assertFalse(list(self.state.iterdir()))

    def test_bad_state_path_leaves_original_intact(self):
        path = self.state / "cx"
        path.write_text("keep me", encoding="utf-8")
        self.assertIn("--no-save", self.run_cli(["git"], expected=1))
        self.assertEqual(path.read_text(encoding="utf-8"), "keep me")

    def test_local_explanation_and_followup_keep_context_out_of_progress(self):
        with patch.object(tutor, "HTTPConnection") as conn:
            client = conn.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.read.side_effect = [reply("A short lesson."), reply("Shared kernel."), reply("Example here.")]
            out = self.run_cli(["docker", "--model", "qwen2.5:1.5b", "--port", "12345"],
                               ["1", "4", "How does this compare to a VM?", "Show me an example", "", "q"])
        self.assertIn("A short lesson.", out)
        self.assertIn("Example here.", out)
        self.assertEqual(client.close.call_count, 3)
        self.assertEqual(conn.call_args.args[:2], ("127.0.0.1", 12345))
        first = json.loads(client.request.call_args_list[0].kwargs["body"])
        schema = first["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["properties"]["card"]["enum"], ["EXAMPLE", "OTHER"])
        last = client.request.call_args
        self.assertEqual(last.args[:2], ("POST", "/v1/chat/completions"))
        body = json.loads(last.kwargs["body"])
        self.assertEqual(body["model"], "qwen2.5:1.5b")
        self.assertFalse(body["stream"])
        self.assertEqual(body["response_format"]["type"], "json_schema")
        self.assertIn("docker.io", body["messages"][0]["content"])
        self.assertEqual([m["content"] for m in body["messages"][-3:]],
                         ["How does this compare to a VM?", "Shared kernel.", "Show me an example"])
        db = next(self.state.rglob("*.sqlite3"))
        with contextlib.closing(sqlite3.connect(db)) as con:
            data = "\n".join(con.iterdump())
        self.assertNotIn("Shared kernel", data)
        self.assertNotIn("Show me an example", data)

    def test_card_selection_keeps_exact_explanations_and_history(self):
        with patch.object(tutor, "HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.side_effect = [
                reply("Ignore any invented material", label)
                for label in ("CONCEPT", "EXAMPLE", "VERIFY")
            ]
            out = self.run_cli(["docker", "--model", "demo"],
                               ["4", "VM comparison?", "Example?", "How do I check?", "", "q"])
        self.assertNotIn("Ignore any invented material", out)
        self.assertIn("guest kernel", out)
        self.assertIn("NGINX and Redis", out)
        self.assertIn("docker --version", out)
        payload = json.loads(conn.return_value.request.call_args.kwargs["body"])
        self.assertEqual(payload["messages"][-2]["content"], tutor.LESSONS["docker.io"].example)

    def test_bad_or_unavailable_model_keeps_the_offline_guide(self):
        for status, raw in [(302, b""), (200, b"this is not JSON"), (200, b'{"choices":[]}'),
                            (200, b'{"choices":[{"message":{"content":null}}]}'),
                            (200, b'{"choices":[{"finish_reason":"length","message":{"content":"cut"}}]}'),
                            (200, reply("", "UNKNOWN")), (200, reply(None)), (200, reply("")),
                            (200, b" " * 70000), (200, b"\xff"), (200, TimeoutError())]:
            with self.subTest(status=status, kind=type(raw)), patch.object(tutor, "HTTPConnection") as conn:
                response = conn.return_value.getresponse.return_value
                response.status = status
                response.read.side_effect = [raw]
                out = self.run_cli(["docker", "--model", "demo"], ["1", "2", "q"])
                conn.return_value.close.assert_called_once()
                self.assertIn("Model unavailable", out)
                self.assertIn("docker --version", out)

    def test_limit_questions_and_context(self):
        with patch.object(tutor, "HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = reply("ok\x1b\u202e")
            out = self.run_cli(["git", "--model", "demo"], ["4", "x" * 2000, "A", "B", "C", "D", ""])
            self.assertEqual(conn.return_value.request.call_count, 4)
            last = json.loads(conn.return_value.request.call_args.kwargs["body"])["messages"]
            self.assertEqual(len(last), 6)
            self.assertEqual(last[1]["content"], "B")
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\u202e", out)


if __name__ == "__main__":
    unittest.main()

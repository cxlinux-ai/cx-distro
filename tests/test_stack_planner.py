# SPDX-License-Identifier: BUSL-1.1
import contextlib
import io
import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import stack_planner as planner
import stack_templates as stacks


class StackPlanTests(unittest.TestCase):
    hardware = stacks.Hardware("x86_64", 8192, 8192)

    def cli(self, *args, expected=0):
        log = io.StringIO()
        runner = Mock()
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            code = stacks.main(["plan", *args], detect=lambda: self.hardware, runner=runner)
        self.assertEqual(code, expected, log.getvalue())
        runner.assert_not_called()
        return log.getvalue()

    def test_combines_goals_in_order_and_reuses_packages(self):
        text = self.cli("Set up React, then Angular and PostgreSQL plus React")
        self.assertIn("1. mern", text)
        self.assertIn("2. mean", text)
        self.assertIn("3. postgres", text)
        self.assertNotIn("4.", text)
        self.assertIn("avoid 3 repeated", text)
        self.assertIn("Packages (9): nodejs npm node-express node-react node-react-dom "
                      "node-typescript postgresql postgresql-client libpq-dev", text)

    def test_two_answers_retain_previous_goals(self):
        args = ["Install Docker and a web app, then a database"]
        self.assertIn("Angular", self.cli(*args, expected=2))
        args += ["--reply", "MERN"]
        text = self.cli(*args, expected=2)
        self.assertIn("MariaDB", text)
        self.assertNotIn("Packages (", text)
        result = self.cli(*args, "--reply", "postgres")
        self.assertIn("1. devops", result)
        self.assertIn("2. mern", result)
        self.assertIn("3. postgres", result)

    def test_interactive_answers_are_scoped_to_this_session(self):
        with patch("builtins.input", side_effect=["mean", "skip", "also add postgres", "Angular", ""]):
            text = self.cli("Node.js and an unknown tool", "--interactive")
        self.assertIn("Selected so far: mean", text)
        self.assertIn("2. postgres", text)
        self.assertNotIn("3. mean", text)
        self.assertIn("node-typescript", text)
        self.assertNotIn("node-react", text)
        with patch("builtins.input", side_effect=EOFError):
            self.assertNotIn("Packages (", self.cli("Node.js", "--interactive", expected=2))
        self.assertIn("Angular", self.cli("Node.js", expected=2))

    def test_each_new_goal_must_be_resolved_before_showing_packages(self):
        with patch("builtins.input", side_effect=["a web app", EOFError]):
            self.assertNotIn("Packages (", self.cli("postgres", "--interactive", expected=2))
        with patch("builtins.input", side_effect=EOFError):
            self.assertIn("postgresql-client", self.cli("postgres", "--interactive"))

    def test_alternatives_require_a_choice_and_compound_goals_keep_order(self):
        text = self.cli("PostgreSQL or MariaDB", expected=2)
        self.assertIn("Which alternative?", text)
        self.assertNotIn("Packages (", text)
        text = self.cli("PostgreSQL with PHP")
        self.assertIn("1. postgres", text)
        self.assertIn("2. lamp", text)

    def test_gpu_limit_only_applies_to_the_selected_alternative(self):
        request = "PostgreSQL or GPU ML"
        self.assertIn("postgres, ml", self.cli(request, expected=2))
        text = self.cli(request, "--reply", "postgres")
        self.assertIn("postgresql-client", text)
        self.assertNotIn("python3-sklearn", text)
        self.assertIn("CPU", self.cli(request, "--reply", "ml", expected=2))
        text = self.cli(request, "--reply", "ml", "--reply", "ml")
        self.assertIn("python3-sklearn", text)
        self.assertNotIn("postgresql-client", text)

    def test_ambiguous_component_preserves_the_other_stack(self):
        request = "PostgreSQL with Node.js"
        prompt = self.cli(request, expected=2)
        self.assertIn("Angular", prompt)
        self.assertNotIn("Packages (", prompt)
        result = self.cli(request, "--reply", "mern")
        self.assertIn("1. postgres", result)
        self.assertIn("2. mern", result)
        self.assertIn("node-react", result)
        text = self.cli("Node.js with Angular and a database", "--reply", "postgres")
        self.assertIn("1. mean", text)
        self.assertIn("2. postgres", text)

    def test_requested_versions_require_consent_to_manifest_defaults(self):
        for request in ("PostgreSQL 15", "postgres@15.1", "PostgreSQL v15", "postgres=15"):
            with self.subTest(request=request):
                text = self.cli(request, expected=2)
                self.assertIn("version", text)
                self.assertNotIn("Packages (", text)
                self.assertIn("postgresql-client", self.cli(request, "--reply", "postgres"))
        self.cli("On host 15 install PostgreSQL for 3 users")
        self.cli("PostgreSQL 15 or React", "--reply", "mern")
        self.assertIn("version", self.cli("Node.js 22", "--reply", "mean", expected=2))
        text = self.cli("GPU ML with TensorFlow 2.15", expected=2)
        self.assertIn("version", text)
        self.assertIn("CPU", text)

    def test_gpu_goal_needs_explicit_cpu_fallback_and_sufficient_ram(self):
        request = "I need to run machine learning models on my GPU"
        self.assertIn("CPU", self.cli(request, expected=2))
        self.assertIn("python3-sklearn", self.cli(request, "--reply", "ml"))
        self.hardware = stacks.Hardware("x86_64", 4096, 8192)
        text = self.cli("Install PostgreSQL and machine learning", expected=1)
        self.assertIn("ml: RAM requires 8192 MiB", text)
        self.assertNotIn("Packages (", text)

    def test_bad_answers_or_empty_plans_never_produce_package_arguments(self):
        for args in [
            (", ;",), ("unknown", "--reply", "skip"), ("ml", "--reply", "lamp"),
            ("web app", "--reply", "../../my.yaml"), ("ml", "--port", "0"),
            ("Node.js", "--reply", "postgres"), ("web app", "--reply=-y"),
        ]:
            with self.subTest(args=args):
                self.assertNotIn("Packages (", self.cli(*args, expected=1))

    def test_exclusions_and_unrecognized_goals_do_not_silently_install(self):
        for goal in ("PHP without MariaDB", "PHP excluding MariaDB", "PHP excluding MySQL",
                     "remove postgres", "redis", "Apache and redis"):
            with self.subTest(goal=goal):
                self.assertNotIn("Packages (", self.cli(goal, expected=2))

    def test_uses_manifest_validation_and_cross_template_version_checks(self):
        original = stacks.validate_template

        def pin(path):
            template = original(path)
            if template.name == "mean":
                return replace(template, packages=("nodejs@20",))
            return template

        with patch.object(stacks, "validate_template", side_effect=pin):
            text = self.cli("Angular and React", expected=1)
        self.assertIn("conflicting package requirements", text)
        self.assertNotIn("Packages (", text)

    def test_local_hint_never_selects_a_stack_without_confirmation(self):
        args = ["a music player", "--model", "local-test", "--port", "12345"]
        with patch.object(planner.http.client, "HTTPConnection") as http:
            conn = http.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.return_value = completion('{"stack":"mern"}')
            text = self.cli(*args, expected=2)
            http.assert_called_once_with("127.0.0.1", 12345, timeout=20)
            conn.close.assert_called_once()
            method, path, body, headers = conn.request.call_args.args
            self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
            self.assertEqual(headers, {"Content-Type": "application/json"})
            self.assertIn("Local model suggests mern", text)
            self.assertNotIn("Packages (", text)
            self.assertEqual(json.loads(body)["messages"][-1]["content"], args[0])
            text = self.cli(*args, "--reply", "postgres")
            self.assertIn("postgresql-client", text)
            self.assertNotIn("node-react", text)

    def test_bad_or_offline_models_leave_an_unresolved_question(self):
        with patch.object(planner.http.client, "HTTPConnection") as http:
            conn = http.return_value
            response = conn.getresponse.return_value
            for status, body in [
                (503, b""), (200, b"bad json"), (200, b"{}"), (200, b"x" * 65537),
                (200, completion('{"stack":"../../elsewhere"}')),
                (200, completion('{"stack":["lamp"]}')),
                (200, completion('{"stack":"lamp","packages":["extra"]}')),
                (200, completion('{"stack":"unknown"}')),
            ]:
                with self.subTest(status=status, body_size=len(body)):
                    response.status, response.read.return_value = status, body
                    text = self.cli("custom request", "--model", "test", expected=2)
                    self.assertIn("No clear match", text)
            conn.request.side_effect = TimeoutError
            self.assertIn("No clear match", self.cli("custom", "--model", "test", expected=2))

    def test_model_access_is_opt_in_and_skipped_for_known_goals(self):
        with patch.object(planner.http.client, "HTTPConnection") as http:
            self.cli("custom", expected=2)
            self.cli("PostgreSQL and Apache", "--model", "test")
            self.cli("web", "--model", "test", expected=2)
            http.assert_not_called()


def completion(content):
    return json.dumps({"choices": [{"message": {"content": content}}]}).encode()


if __name__ == "__main__":
    unittest.main()

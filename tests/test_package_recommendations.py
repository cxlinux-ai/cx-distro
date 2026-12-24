"""No test invokes APT, a model, or the user's state directory."""

import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, closing, nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools import collection_manager as cm
from tools import package_recommendations as rec


def fake_apt(command, **kwargs):
    if command[:3] == ["apt-cache", "show", "--no-all-versions"]:
        return subprocess.CompletedProcess(command, 0, stdout="")
    if command[:2] == ["apt-cache", "policy"]:
        policy = "".join(
            f"{name}:\n  Installed: (none)\n  Candidate: 1.0\n" for name in command[2:]
        )
        return subprocess.CompletedProcess(command, 0, stdout=policy)
    if command[:3] == ["apt-get", "install", "--no-remove"]:
        return subprocess.CompletedProcess(command, 0)
    if command[:4] == ["apt-get", "--simulate", "install", "--no-remove"]:
        return subprocess.CompletedProcess(command, 0)
    if command[:4] == [
        "dpkg-query",
        "-W",
        r"-f=${Package}\t${db:Status-Status}\n",
        "--",
    ]:
        output = "".join(f"{name}\tinstalled\n" for name in command[4:])
        return subprocess.CompletedProcess(command, 0, stdout=output)
    raise AssertionError(command)


class RecommendationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.state = self.home / ".local/state/cx/recommendations.sqlite3"
        self.out = io.StringIO()
        self.err = io.StringIO()
        self.run = Mock(side_effect=fake_apt)
        self.ask = Mock(return_value="")
        self.stdin = Mock()
        self.stdin.isatty.return_value = True
        self.stdout_tty = Mock(return_value=True)
        self.tracing = Mock(return_value=nullcontext())
        stack = ExitStack()
        self.addCleanup(stack.close)
        for override in (
            patch.object(Path, "home", return_value=self.home),
            patch.object(subprocess, "run", self.run),
            patch("builtins.input", self.ask),
            patch.dict(os.environ, {"DEBIAN_FRONTEND": "readline"}),
            patch.dict(
                sys.modules,
                {"langsmith": SimpleNamespace(tracing_context=self.tracing)},
            ),
            patch.object(sys, "stdin", self.stdin),
            patch.object(self.out, "isatty", self.stdout_tty),
            redirect_stdout(self.out),
            redirect_stderr(self.err),
        ):
            stack.enter_context(override)

    def suggest(self, *packages, **options):
        start = self.out.tell()
        rec.after_install(packages, **options)
        return [
            line.split()[1]
            for line in self.out.getvalue()[start:].splitlines()
            if line.startswith("  - ")
        ]

    def rows(self, sql):
        with closing(sqlite3.connect(self.state)) as db:
            return db.execute(sql).fetchall()

    def test_cli_defaults_and_failure_leave_no_state(self):
        with patch.object(
            cm, "install_collection", return_value=["python3"]
        ) as install:
            self.assertEqual(cm.main(["install", "demo"]), 0)
            install.side_effect = cm.CollectionError("failed")
            self.assertEqual(
                cm.main(["install", "demo", "--recommendations", "normal"]), 2
            )
        self.suggest("nodejs", level="off")
        self.suggest("-q", "/tmp/bad", "bad name", "--option", "trailing-")
        self.assertFalse(self.state.exists())
        self.run.assert_not_called()

    def test_cli_success_after_yes_is_display_only(self):
        args = ["install", "demo", "-y", "--context", "dev", "--recommendations", "low"]
        with patch.object(
            cm, "install_collection", return_value=["git@2.0", "curl"]
        ) as install:
            self.assertEqual(cm.main(args), 0)
        self.assertTrue(install.call_args.kwargs["assume_yes"])
        self.assertIn("git-doc", self.out.getvalue())
        self.assertNotIn("git-lfs", self.out.getvalue())
        self.ask.assert_not_called()
        self.assertEqual(self.rows("SELECT names FROM installs"), [("curl git",)])

    def test_distinct_prior_installations_and_pins(self):
        self.assertEqual(self.suggest("sample", "other", "other", "third"), [])
        self.suggest("sample@2", "other:amd64")
        self.suggest("unrelated", "extra")
        self.assertEqual(self.suggest("sample"), ["other", "third"])
        self.assertIn("2 shared local installs", self.out.getvalue())
        self.assertIn("1 shared local install)", self.out.getvalue())
        self.assertEqual(self.suggest("sample", "other@1", "third"), [])

    def test_server_history_never_suggests_packages_to_dev_and_vice_versa(self):
        self.suggest("sample", "daemon", context="server")
        self.suggest("sample", "compiler", context="dev")
        self.assertEqual(self.suggest("sample", context="dev"), ["compiler"])
        self.assertEqual(self.suggest("sample", context="server"), ["daemon"])
        self.assertEqual(self.suggest("sample"), [])

    def test_history_is_bounded(self):
        with closing(sqlite3.connect(":memory:")) as db:
            rec._record(db, {"first", "forgotten"})
            for _ in range(99):
                rec._record(db, {"recent"})
            self.assertEqual(rec._record(db, {"first"}), {})
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM installs").fetchone(), (100,)
            )

    def test_role_and_limits(self):
        self.assertEqual(self.suggest("python3"), ["python3-venv"])
        self.assertEqual(
            self.suggest("python3", context="server"), ["gunicorn", "python3-venv"]
        )
        self.assertEqual(
            self.suggest("python3", context="dev", level="low"), ["python3-dev"]
        )
        self.assertEqual(len(self.suggest("python3", "git", "curl", context="dev")), 3)
        self.assertEqual(
            len(self.suggest("python3", "git", "curl", context="dev", level="high")), 5
        )

    def test_apt_policy_is_authoritative(self):
        self.run.side_effect = None
        self.run.return_value.stdout = (
            "python3-dev:\n  Installed: 3.12\n  Candidate: 3.13\n"
            "python3-pip:\n  Installed: (none)\n  Candidate: (none)\n"
            "python3-venv:\n  Installed: (none)\n  Candidate: 3.12\n"
            "unexpected:\n  Installed: (none)\n  Candidate: 3.12\n"
        )
        self.assertEqual(self.suggest("python3", context="dev"), ["python3-venv"])
        self.assertEqual(self.run.call_args.kwargs["env"]["LC_ALL"], "C")
        self.run.return_value.stdout = "npm:\n  Candidate: 9.0\n"
        self.assertEqual(self.suggest("nodejs"), [])

    def test_first_run_uses_only_unambiguous_optional_apt_fields(self):
        data = (
            "Package: new-tool\n"
            "Depends: mandatory\n"
            "Suggests: docs, extra | alternative, versioned (>= 3),\n"
            " optional, new-tool, --unknown\n"
            "Recommends: plugin\n"
            "Description: example\n"
            " Suggests: not-metadata\n"
        )
        self.run.side_effect = [
            subprocess.CompletedProcess([], 0, stdout=data),
            fake_apt(["apt-cache", "policy", "plugin", "docs", "optional"]),
        ]
        self.assertEqual(self.suggest("new-tool"), ["plugin", "docs", "optional"])
        self.assertEqual(
            self.run.call_args.args[0],
            ["apt-cache", "policy", "plugin", "docs", "optional"],
        )
        self.assertIn("APT recommends", self.out.getvalue())

    def test_no_installs_or_preferences_without_explicit_answer(self):
        for reply in ("", "maybe", EOFError(), KeyboardInterrupt()):
            self.ask.side_effect = [reply]
            self.assertEqual(self.suggest("curl"), ["jq"])
        self.assertEqual(self.rows("SELECT * FROM choices"), [])
        self.assertEqual(self.run.call_count, 4)

    def test_noninteractive_sessions_do_not_prompt(self):
        self.stdin.isatty.return_value = False
        self.suggest("curl")
        self.stdin.isatty.return_value = True
        self.stdout_tty.return_value = False
        self.suggest("curl")
        self.stdout_tty.return_value = True
        with patch.dict(os.environ, {"DEBIAN_FRONTEND": "noninteractive"}):
            self.suggest("curl")
        self.ask.assert_not_called()
        self.assertEqual(self.rows("SELECT * FROM choices"), [])

    def test_explicit_decline_is_remembered_per_context(self):
        self.ask.return_value = "No"
        self.assertEqual(self.suggest("curl"), ["jq"])
        self.assertEqual(self.suggest("curl"), [])
        self.assertEqual(self.suggest("curl", context="server"), ["jq"])
        self.assertEqual(self.run.call_count, 2)

    def test_yes_installs_once_and_boosts_accepted_packages(self):
        self.ask.return_value = " Y "
        self.assertEqual(self.suggest("curl", context="dev"), ["jq"])
        self.assertEqual(
            self.run.call_args_list[2].args[0],
            ["apt-get", "install", "--no-remove", "jq"],
        )
        self.assertEqual(self.run.call_count, 4)
        self.assertEqual(
            self.suggest("git", "curl", context="dev", interactive=False)[0], "jq"
        )
        self.assertIn("accepted previously", self.out.getvalue())
        self.ask.assert_called_once()

    def test_partial_acceptance_uses_only_the_named_packages(self):
        self.ask.return_value = "git-lfs jq git-lfs"
        offered = self.suggest("git", "curl", context="dev")
        self.assertEqual(offered, ["git-doc", "git-lfs", "jq"])
        plan = ["install", "--no-remove", "git-lfs", "jq"]
        self.assertEqual(
            [call.args[0] for call in self.run.call_args_list[1:3]],
            [["apt-get", "--simulate", *plan], ["apt-get", *plan]],
        )
        self.assertEqual(self.run.call_args.args[0][4:], ["git-lfs", "jq"])
        self.assertEqual(
            self.rows("SELECT name, accepted FROM choices ORDER BY name"),
            [("git-lfs", 1), ("jq", 1)],
        )

    def test_simulated_success_does_not_boost_an_absent_package(self):
        def simulate(command, **kwargs):
            if command[0] == "dpkg-query":
                return subprocess.CompletedProcess(command, 1, stdout="")
            return fake_apt(command, **kwargs)

        self.run.side_effect = simulate
        self.ask.return_value = "yes"
        self.suggest("curl")
        self.assertEqual(self.rows("SELECT * FROM choices"), [])
        self.suggest("curl", interactive=False)
        self.assertNotIn("accepted previously", self.out.getvalue())

    def test_partial_install_records_only_confirmed_names(self):
        def partial(command, **kwargs):
            if command[0] == "dpkg-query":
                output = "git-doc\tunpacked\njq\tinstalled\nother\tinstalled\n"
                return subprocess.CompletedProcess(command, 1, stdout=output)
            return fake_apt(command, **kwargs)

        self.run.side_effect = partial
        self.ask.return_value = "yes"
        self.suggest("git", "curl", context="dev")
        self.assertEqual(self.rows("SELECT name, accepted FROM choices"), [("jq", 1)])

    def test_dpkg_error_discards_incomplete_results(self):
        def broken(command, **kwargs):
            if command[0] == "dpkg-query":
                return subprocess.CompletedProcess(command, 2, stdout="jq\tinstalled\n")
            return fake_apt(command, **kwargs)

        self.run.side_effect = broken
        self.ask.return_value = "yes"
        self.suggest("curl")
        self.assertEqual(self.rows("SELECT * FROM choices"), [])

    def test_unknown_selection_never_installs_or_records_a_choice(self):
        self.ask.return_value = "jq unlisted"
        self.suggest("curl")
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.rows("SELECT * FROM choices"), [])

    def test_combined_plan_failure_is_not_an_install_or_a_preference(self):
        self.ask.return_value = "yes"
        self.run.side_effect = [
            fake_apt(["apt-cache", "policy", "git-doc", "git-lfs"]),
            subprocess.CalledProcessError(100, ["apt-get", "--simulate"]),
        ]
        self.suggest("git", context="dev")
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.run.call_args.args[0][:2], ["apt-get", "--simulate"])
        self.assertEqual(self.rows("SELECT * FROM choices"), [])
        self.assertIn("No recommendations installed", self.err.getvalue())

    def test_optional_failures_never_turn_success_into_a_failed_collection(self):
        self.ask.return_value = "yes"
        for failure in (
            FileNotFoundError("apt-cache"),
            subprocess.TimeoutExpired("apt-cache", 10),
        ):
            self.run.side_effect = failure
            self.suggest("nodejs")
        self.run.side_effect = [
            fake_apt(["apt-cache", "policy", "npm"]),
            fake_apt(["apt-get", "--simulate", "install", "--no-remove", "npm"]),
            subprocess.CalledProcessError(1, ["apt-get"]),
        ]
        self.suggest("nodejs")
        self.assertEqual(self.rows("SELECT * FROM choices"), [])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM installs"), [(3,)])
        broken = self.home / "broken"
        broken.write_text("not a database", encoding="utf-8")
        self.suggest("nodejs", state=broken)
        self.assertEqual(
            self.err.getvalue().count("Optional recommendation step failed"), 4
        )

    def test_model_may_only_reorder_available_candidates(self):
        client = Mock()
        client.return_value.invoke.return_value.content = json.dumps(
            {"order": ["python3-venv", "gunicorn"]}
        )
        with patch.dict(
            sys.modules, {"langchain_ollama": SimpleNamespace(ChatOllama=client)}
        ):
            self.suggest("unrelated", "private")
            self.assertEqual(
                self.suggest("python3", context="server", level="low", model="test"),
                ["python3-venv"],
            )
        prompt = client.return_value.invoke.call_args.args[0]
        self.tracing.assert_called_once_with(enabled=False)
        self.assertIn("server", prompt)
        self.assertNotIn("private", prompt)
        self.assertNotIn("python3-pip", prompt)
        self.assertIs(client.call_args.kwargs["reasoning"], False)
        self.assertEqual(client.call_args.kwargs["base_url"], "http://127.0.0.1:11434")

    def test_missing_or_unusable_model_preserves_local_ranking(self):
        expected = ["gunicorn", "python3-venv"]
        with patch.dict(sys.modules, {"langchain_ollama": None}):
            self.assertEqual(
                self.suggest("python3", context="server", model="test"), expected
            )
        client = Mock()
        with patch.dict(
            sys.modules, {"langchain_ollama": SimpleNamespace(ChatOllama=client)}
        ):
            for reply in (
                "bad",
                "{}",
                '{"order":["extra"]}',
                '{"order":["gunicorn","gunicorn"]}',
            ):
                client.return_value.invoke.return_value.content = reply
                self.assertEqual(
                    self.suggest("python3", context="server", model="test"), expected
                )
            client.return_value.invoke.side_effect = TimeoutError()
            self.assertEqual(
                self.suggest("python3", context="server", model="test"), expected
            )
        self.assertIn("Using local ranking", self.err.getvalue())

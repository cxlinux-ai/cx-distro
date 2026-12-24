# SPDX-License-Identifier: BUSL-1.1
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import package_alternatives as alt


def version(number="1", provides=("httpd",)):
    return SimpleNamespace(version=number, provides=provides, summary="Example HTTP server")


def package(name, candidate=None, installed=None):
    return SimpleNamespace(name=name, candidate=candidate, installed=installed)


class Cache(dict):
    def __init__(self, *packages, providers=()):
        super().__init__((pkg.name, pkg) for pkg in packages)
        self.providers = providers

    def get_providing_packages(self, name, candidate_only, include_nonvirtual):
        assert not candidate_only and include_nonvirtual
        return self.providers if name == "httpd" else ()


class AlternativesTests(unittest.TestCase):
    def setUp(self):
        self.server = package("apache2", version())
        self.cache = Cache(self.server, providers=[self.server])

    def test_available_including_cpp(self):
        c = Cache(package("g++", version("1", ())))
        self.assertIsNone(alt.options(c, "g++", [], {}, lambda *_: 0))

    def test_invalid_arguments_never_reach_apt(self):
        for request, other in [("--help", []), ("curl-", []), ("tool", ["-o"]), ("tool", ["bad/path"])]:
            with self.assertRaises(ValueError):
                alt.options(self.cache, request, other, {}, self.fail)

    def test_candidate_lost_capability_but_installed_version_can_stay(self):
        old = package("original", version("2", ()), version("1"))
        stale = package("stale", version("3", ()))
        calls = []

        def resolve(spec, other):
            calls.append((spec, other))
            return 0

        rows = alt.options(Cache(providers=[old, stale]), "httpd", ["extra=3"], {}, resolve)
        self.assertEqual(calls, [("original=1", ["extra=3"])])
        self.assertTrue(rows[0]["installed"])

    def test_resolution_in_context_and_deduplication(self):
        other = package("other", version())
        cache = Cache(providers=[self.server, other, self.server])
        calls = []

        def resolve(spec, companions):
            calls.append((spec, companions))
            return None if spec == "other=1" and "plugin=2" in companions else 3

        rows = alt.options(cache, "apache-server", ["plugin=2"], {"other": 5}, resolve)
        self.assertEqual(len(calls), 2)
        self.assertEqual([r["package"] for r in rows], ["apache2=1"])
        self.assertEqual(rows[0]["changes"], 3)

    def test_no_spelling_fallback_for_incompatible_providers(self):
        cache = Cache(package("httpd1", version()), providers=[self.server])
        self.assertEqual(alt.options(cache, "httpd", [], {}, lambda *_: None), [])

    def test_typo_is_not_a_claim_of_equivalence(self):
        cache = Cache(package("postgresql", version()), package("progress", version()))
        rows = alt.options(cache, "postgress", [], {}, lambda *_: 2)
        self.assertEqual(rows[0]["package"], "postgresql=1")
        self.assertEqual(rows[-1]["reason"], "similar name only")

    def test_real_ratings_only(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "ratings.json"
            for data in ([], {"alt": 8}, {"alt": True}, {"alt": "excellent"}):
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    alt.load_ratings(path)
            path.write_text('{"nginx": 4.5}')
            cache = Cache(providers=[self.server, package("nginx", version())])
            rows = alt.options(cache, "apache-server", [], alt.load_ratings(path), lambda *_: 1)
            self.assertEqual(rows[0]["rating"], 4.5)
            self.assertIsNone(rows[1]["rating"])

    @patch("package_alternatives.subprocess.run")
    def test_simulation_not_install(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, "Inst demo\nInst dep\nConf demo\n")
        self.assertEqual(alt.simulate("demo=1", ["addon=4"]), 2)
        self.assertEqual(run.call_args.args[0], [
            "apt-get", "--simulate", "--no-remove", "install", "demo=1", "addon=4",
        ])
        run.return_value = subprocess.CompletedProcess([], 100, "")
        self.assertIsNone(alt.simulate("demo=1", []))

    @patch("package_alternatives.http.client.HTTPConnection")
    def test_model_can_only_choose_an_exact_checked_version(self, http):
        conn = http.return_value
        cache = Cache(providers=[self.server, package("nginx", version())])
        rows = alt.options(cache, "apache-server", [], {}, lambda *_: 1)
        response = conn.getresponse.return_value
        response.status = 200
        for choice in ("other=1", "nginx=2", "nginx=1"):
            response.read.return_value = json.dumps({"response": json.dumps({"package": choice})})
            self.assertEqual(alt.prefer_model(rows, "example", "proxy"), choice == "nginx=1")
        self.assertEqual(rows[0]["package"], "nginx=1")
        self.assertNotIn("companion", conn.request.call_args.args[2])
        response.read.return_value = b"wrong format"
        self.assertFalse(alt.prefer_model(rows, "test", "web server"))
        response.status = 404
        self.assertFalse(alt.prefer_model(rows, "test", "web server"))
        conn.request.side_effect = TimeoutError
        self.assertFalse(alt.prefer_model(rows, "test", "web server"))
        self.assertEqual(rows[0]["package"], "nginx=1")
        conn.close.assert_called()

    @patch("package_alternatives.subprocess.run")
    def test_cli(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, "")
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(alt.main(["apache2"], self.cache), 0)
            self.assertEqual(alt.main(["nonexistent"], self.cache), 1)
            self.assertEqual(alt.main(["../bad"], self.cache), 2)
            with patch.object(alt, "prefer_model", return_value=False):
                self.assertEqual(alt.main(["httpd", "--model", "local"], self.cache), 0)
        self.assertIn("already available", out.getvalue())
        self.assertIn("unrated", out.getvalue())
        self.assertIn("provides httpd", out.getvalue())
        self.assertIn("Keeping the APT ranking", err.getvalue())


if __name__ == "__main__":
    unittest.main()

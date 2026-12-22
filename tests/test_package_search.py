# SPDX-License-Identifier: BUSL-1.1
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools import package_search as ps


CATALOG = [
    ps.Package("apache2", "web", "Apache HTTP Server"),
    ps.Package("caddy", "httpd", "Lightweight web server"),
    ps.Package("nginx", "web", "Web/proxy server"),
    ps.Package("libnginx", "libs", "web server module"),
    ps.Package("nginx-doc", "doc", "manual"),
    ps.Package("postgresql", "database", "SQL server"),
    ps.Package("postgis", "misc", "Geographic objects for PostgreSQL"),
    ps.Package("gimp", "graphics", "Image manipulation"),
    ps.Package("g++", "devel", "GNU C++ compiler"),
    ps.Package("find", "utils", "find files"),
]


def names(q, **kwargs):
    return [p.name for p, _ in ps.search(CATALOG, q, **kwargs)[1]]


class SearchTests(unittest.TestCase):
    def test_example_queries(self):
        self.assertEqual(names("web server", limit=3), ["nginx", "apache2", "caddy"])
        self.assertEqual(ps.search(CATALOG, "postgress")[0], ["postgresql"])
        self.assertEqual(names("postgress")[:2], ["postgresql", "postgis"])

    def test_aliases_and_transposition(self):
        self.assertEqual(names("HTTP server"), names("webserver"))
        self.assertEqual(names("pgsql"), names("postgres"))
        for typo in ("ngin", "nginxx", "ngnix", "nginxz", "nginx.", "nginx", "nginz"):
            with self.subTest(typo):
                self.assertEqual(names(typo)[0], "nginx")

    def test_positive_and_negative(self):
        self.assertEqual(names("find me a web server without Apache or caddy")[0], "nginx")
        self.assertNotIn("apache2", names("web server excluding Apache"))
        self.assertEqual(names("I need a tool to edit photos"), ["gimp"])
        self.assertEqual(names("I want to compile C++"), ["g++"])

    def test_exact_name_even_for_filler_or_punctuation(self):
        self.assertEqual(names("find"), ["find"])
        self.assertEqual(names("g++"), ["g++"])
        self.assertEqual(names("nginx")[:2], ["nginx", "nginx-doc"])

    def test_section_and_unavailable_alias(self):
        self.assertEqual(names("web server", category="HTTPD"), ["caddy"])
        self.assertEqual(names("web server", category="unknown"), [])
        self.assertEqual(names("media player"), [])
        self.assertEqual(ps.search(CATALOG, "ngnix", "graphics")[0], [])

    def test_generic_and_stable(self):
        self.assertEqual(names("geographic objects"), ["postgis"])
        self.assertEqual(ps.search(CATALOG, "server"), ps.search(reversed(CATALOG), "server"))
        self.assertEqual(ps.search(CATALOG, "vim")[0], [])
        with self.assertRaises(ValueError):
            names("!!!")

    def test_tied_suggestions(self):
        packages = [ps.Package(p, "misc", "") for p in ("timer", "time")]
        suggestions, results = ps.search(packages, "times")
        self.assertEqual(suggestions, ["time", "timer"])
        self.assertEqual(len(results), 2)

    def test_history_cap_and_repeat(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "cx/history"
            for i in range(53):
                ps.history(file, f"web  {i}")
            ps.history(file, "web\n10")
            lines = ps.history(file)
            self.assertEqual(len(set(lines)), 50)
            self.assertEqual(lines[:2], ["web 10", "web 52"])
            self.assertNotIn("web 0", lines)

    @patch.object(ps, "local_packages", return_value=CATALOG)
    def test_cli_history_opt_in(self, index):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {"XDG_STATE_HOME": d}):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(ps.main(["postgress"]), 0)
                self.assertIn("Did you mean: postgresql?", out.getvalue())
                self.assertFalse(ps.history_path().exists())
                self.assertEqual(ps.main(["--remember", "web", "server"]), 0)
                self.assertEqual(ps.main(["no-such-tool"]), 1)
                self.assertEqual(ps.main(["--history"]), 0)
                self.assertTrue(out.getvalue().endswith("web server\n"))
                self.assertEqual(index.call_count, 3)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                ps.main(["--limit", "0", "nginx"])

    def test_local_index(self):
        ns = SimpleNamespace
        version = ns(section="universe/web", translated_description=ns(file_list=[1]))
        pkg = ns(name="sample", candidate=version)
        other = ns(name="another", candidate=ns(section=None, translated_description=None))
        cache = ns(packages=[ns(name="virtual", candidate=None), pkg, pkg, other])
        records = ns(lookup=lambda key: True, short_desc="local summary")
        stub = ns(init=lambda: None, Cache=lambda progress: cache,
                  Policy=lambda _: ns(get_candidate_ver=lambda p: p.candidate),
                  PackageRecords=lambda _: records)
        with patch.dict("sys.modules", {"apt_pkg": stub}):
            self.assertEqual(list(ps.local_packages()), [
                ps.Package("sample", "web", "local summary"),
                ps.Package("another", "", ""),
            ])

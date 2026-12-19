# SPDX-License-Identifier: BUSL-1.1
import contextlib
import io
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "apt" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import dependency_graph as graph

main = runpy.run_path(str(SCRIPTS / "optimize-dependency-tree.py"))["main"]

INDEX = """Package: demo
Version: 1
Depends: virtual, shared, shared

Package: runtime
Version: 1
Provides: virtual
Depends: shared, common

Package: common
Version: 1
Depends: runtime

Package: shared
Version: 1
"""


class GraphTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.index = self.folder / "Packages"
        self.index.write_text(INDEX, encoding="utf-8")

    def cli(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            status = main(["--index", str(self.index), *map(str, args)])
        return status, output.getvalue()

    def test_two_cycles_connected_by_a_one_way_edge(self):
        edges = {"a": ["b"], "b": ["a", "c"], "c": ["c"], "d": ["b", "c"]}
        groups = graph.cycle_groups(edges)
        self.assertEqual(groups, [["a", "b"], ["c"]])
        parents = graph.shortest_parents(edges, ["d"])
        self.assertEqual(parents, {"d": None, "b": "d", "c": "d", "a": "b"})
        source = graph.graph_source(edges, parents, groups)
        self.assertIn('"b" -> "c";', source)
        self.assertIn('"c" -> "c" [color=', source)

    def test_deep_chain_and_multiple_roots(self):
        edges = {str(i): [str(i + 1)] for i in range(2000)}
        edges["2000"] = []
        self.assertEqual(graph.cycle_groups(edges), [])
        parents = graph.shortest_parents(edges, ["0", "1900"])
        self.assertIsNone(parents["1900"])
        self.assertEqual(parents["2000"], "1999")

    def test_check_is_opt_in(self):
        self.assertEqual(self.cli("demo")[0], 0)
        status, output = self.cli("demo", "--check-circular")
        self.assertEqual(status, 1)
        self.assertIn("Circular dependency groups: 1\n  common, runtime", output)
        self.assertEqual(self.cli("shared", "--check-circular")[0], 0)
        self.assertEqual(self.cli("missing", "--check-circular")[0], 1)

    def test_dot_uses_real_provider_and_deduplicates_edges(self):
        path = self.folder / "demo.dot"
        with patch("dependency_graph.subprocess.run") as run:
            self.assertEqual(self.cli("demo", "--graph", path)[0], 0)
            run.assert_not_called()
        dot = path.read_text()
        self.assertEqual(dot.count('"demo" -> "shared"'), 1)
        self.assertIn('"demo" -> "runtime"', dot)
        self.assertNotIn("virtual", dot)
        self.assertEqual(self.cli("shared", "--graph", path)[0], 2)
        self.assertEqual(path.read_text(), dot)

    def test_failed_flush_allows_retry(self):
        dest = self.folder / "demo.dot"
        real_open = Path.open

        @contextlib.contextmanager
        def fail_on_close():
            with real_open(dest, "xb") as stream:
                yield stream
            raise OSError("disk full")

        def failing_open(path, mode="r", **kwargs):
            if path == dest and mode == "xb":
                return fail_on_close()
            return real_open(path, mode, **kwargs)

        with patch.object(Path, "open", failing_open):
            status, log = self.cli("demo", "--graph", dest)
            self.assertEqual(status, 2)
            self.assertIn("disk full", log)
        self.assertFalse(dest.exists())
        self.assertEqual(self.cli("demo", "--graph", dest)[0], 0)

    def test_invalid_names_and_output_formats(self):
        with self.assertRaises(ValueError):
            graph.graph_source({'bad"</script>': []}, {}, [])
        self.assertEqual(self.cli("demo", "--graph", self.folder / "unknown")[0], 2)

    def test_renderer_errors(self):
        path = self.folder / "bad.svg"
        with patch("dependency_graph.subprocess.run", side_effect=FileNotFoundError):
            status, output = self.cli("demo", "--graph", path)
            self.assertEqual(status, 2)
            self.assertIn("Install Graphviz", output)
        failure = subprocess.CalledProcessError(1, "dot", stderr=b"render error")
        with patch("dependency_graph.subprocess.run", side_effect=failure):
            self.assertIn("render error", self.cli("demo", "--graph", path)[1])
        self.assertFalse(path.exists())

    @unittest.skipUnless(shutil.which("dot"), "Graphviz is optional")
    def test_render_all_formats(self):
        html, svg, png = [self.folder / ("demo." + ext) for ext in ("html", "svg", "png")]
        status, output = self.cli("demo", "--graph", html, "--graph", svg, "--graph", png)
        self.assertEqual(status, 0, output)
        self.assertIn("<svg", svg.read_text())
        self.assertTrue(png.read_bytes().startswith(b"\x89PNG"))
        page = html.read_text()
        self.assertIn('"common": "runtime"', page)
        self.assertIn('"shared": "demo"', page)
        self.assertIn('<g id="', page)
        self.assertNotIn("<!DOCTYPE svg", page)


if __name__ == "__main__":
    unittest.main()

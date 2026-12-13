# SPDX-License-Identifier: BUSL-1.1
"""Export the optimizer's selected edges without re-resolving dependencies."""

from __future__ import annotations

import json
import re
import subprocess
from collections import deque
from pathlib import Path


def cycle_groups(edges):
    """Return cyclic strongly connected components, including self-loops."""
    # Kosaraju's two passes. Use explicit stacks for long chains.
    reverse = {node: [] for node in edges}
    for node, children in edges.items():
        for child in children:
            reverse[child].append(node)

    seen = set()
    order = []
    for root in edges:
        stack = [(root, False)]
        while stack:
            node, exiting = stack.pop()
            if exiting:
                order.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                stack.extend((child, False) for child in edges[node])

    groups = []
    for root in reversed(order):
        if root not in seen:
            continue
        stack = [root]
        group = []
        while stack:
            node = stack.pop()
            if node in seen:
                seen.remove(node)
                group.append(node)
                stack.extend(reverse[node])
        if len(group) > 1 or root in edges[root]:
            groups.append(sorted(group))
    return sorted(groups)


def shortest_parents(edges, roots):
    """One predecessor per package, starting at the nearest requested root."""
    parents = dict.fromkeys(sorted(set(roots)))
    queue = deque(parents)
    while queue:
        node = queue.popleft()
        for child in edges[node]:
            if child not in parents:
                parents[child] = node
                queue.append(child)
    return parents


def graph_source(edges, parents, groups):
    """Color exactly the edges internal to cyclic components."""
    membership = {node: i for i, group in enumerate(groups) for node in group}
    lines = [
        'digraph dependencies {',
        '  graph [rankdir=LR, pad=0.3, nodesep=0.35, ranksep=0.75];',
        '  node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=12,'
        ' color="#b6c6d7", fillcolor="#f1f5f9", fontcolor="#142d47", margin="0.18,0.12"];',
        '  edge [color="#8395ac", arrowsize=0.7];',
    ]
    for node, children in edges.items():
        # Package names become DOT identifiers and appear in inline SVG.
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.\-]*", node):
            raise ValueError(f"Invalid package name: {node!r}")
        attrs = []
        if parents[node] is None:
            attrs.append('penwidth=3')
        if node in membership:
            attrs.append('color="#be3447", fillcolor="#fff1f2"')
        lines.append(f'  "{node}" [{", ".join(attrs)}];')
        for child in children:
            cyclic = node in membership and membership[node] == membership.get(child)
            style = ' [color="#be3447", penwidth=2]' if cyclic else ''
            lines.append(f'  "{node}" -> "{child}"{style};')
    return "\n".join(lines + ["}", ""])


def render(path: Path, source: str, parents: dict) -> bytes:
    suffix = path.suffix.lower()
    if suffix == ".dot":
        return source.encode()
    if suffix not in {".html", ".svg", ".png"}:
        raise ValueError("Graph output must end in .html, .dot, .svg or .png")
    fmt = "png" if suffix == ".png" else "svg"
    try:
        data = subprocess.run(
            ["dot", "-T" + fmt], input=source.encode(), capture_output=True, check=True
        ).stdout
    except FileNotFoundError as exc:
        raise ValueError("Install Graphviz (dot) or choose .dot output") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"Graphviz failed: {exc.stderr.decode(errors='replace')}") from exc
    if suffix != ".html":
        return data
    template = Path(__file__).with_name("dependency_graph.html").read_text(encoding="utf-8")
    svg = data.decode()
    return template.replace("<!--GRAPH-->", svg[svg.index("<svg"):]).replace(
        "/*PARENTS*/", json.dumps(parents).replace("<", r"\u003c")
    ).encode()


def export_graph(resolution, paths, check):
    edges = {n: sorted(set(resolution.edges.get(n, []))) for n in sorted(resolution.selected)}
    groups = cycle_groups(edges)
    if check:
        print(f"Circular dependency groups: {len(groups)}")
        for group in groups:
            print("  " + ", ".join(group))
    if paths:
        parents = shortest_parents(edges, resolution.roots.values())
        source = graph_source(edges, parents, groups)
        for path in paths:
            data = render(path, source, parents)
            output = path.open("xb")
            try:
                with output as stream:
                    stream.write(data)
            except OSError:
                path.unlink(missing_ok=True)
                raise
            print(f"Graph saved: {path}")
    return bool(groups)

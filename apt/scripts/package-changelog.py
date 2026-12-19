#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Read, compare and export Debian changelogs from the CX checkout or APT."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import runpy
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HEADER = re.compile(r"^([a-z0-9][a-z0-9+.-]*) \(([^)]+)\) ([^;]+);\s*(.*)$")
SECURITY = re.compile(
    r"\b(?:CVE-\d{4}-\d{4,}|DSA-\d+|security (?:fix(?:es)?|updates?|patch(?:es)?|issues?)"
    r"|fix(?:es|ed)? (?:a )?security)\b", re.I,
)


def fetch(args):
    if args.apt:
        return subprocess.run(
            ["apt-get", "changelog", args.package],
            env={**os.environ, "PAGER": "cat"}, check=True, stdout=subprocess.PIPE,
            encoding="utf-8", errors="replace", timeout=60,
        ).stdout
    path = args.file or ROOT / "packages" / args.package / "debian/changelog"
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as stream:
            return stream.read()
    return path.read_text(encoding="utf-8", errors="replace")


def releases(text):
    """Keep continuation lines. Ignore progress messages outside release blocks."""
    header = None
    changes = []
    for line in text.splitlines():
        match = HEADER.match(line)
        if match:
            if header:
                raise ValueError(f"Missing trailer for {header[1]} {header[2]}")
            header = match
            changes = []
        elif header and line.startswith(" -- "):
            package, version, suite, metadata = header.groups()
            body = "\n".join(changes).strip("\n")
            yield {
                "package": package, "version": version, "suite": suite,
                "metadata": metadata, "date": line[4:].partition("  ")[2].strip(),
                "security": suite.endswith("-security") or bool(SECURITY.search(body)),
                "changes": body,
            }
            header = None
        elif header:
            changes.append(line.rstrip())
    if header:
        raise ValueError(f"Truncated changelog at {header[2]}")


def select(entries, args):
    if not entries:
        raise ValueError("No complete Debian changelog entries found")
    if args.compare:
        lower, upper = args.compare
        compare = runpy.run_path(str(Path(__file__).with_name("optimize-dependency-tree.py")))[
            "debian_version_compare"
        ]
        if compare(lower, upper) >= 0:
            raise ValueError("Expected an increasing version range")
        entries = [entry for entry in entries
                   if compare(lower, entry["version"]) < 0 and compare(entry["version"], upper) <= 0]
    if args.security:
        entries = [entry for entry in entries if entry["security"]]
    if args.search:
        needle = args.search.casefold()
        entries = [entry for entry in entries if any(
            needle in entry[key].casefold() for key in ("package", "version", "suite", "changes")
        )]
    return entries


def formatted(entries):
    blocks = []
    for entry in entries:
        tag = "[security] " if entry["security"] else ""
        blocks.append(f"{tag}{entry['package']} {entry['version']} ({entry['suite']})"
                      f"  {entry['date']}\n{entry['changes']}")
    return "\n\n".join(blocks) or "No matching releases."


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--file", type=Path, help="Local changelog or changelog.gz")
    source.add_argument("--apt", action="store_true", help="Fetch via apt-get changelog")
    parser.add_argument("--compare", nargs=2, metavar=("OLD", "NEW"), help="Show OLD < version <= NEW")
    parser.add_argument("--search", help="Literal case-insensitive filter")
    parser.add_argument("--security", action="store_true", help="Show entries mentioning security fixes")
    parser.add_argument("--json", action="store_true", help="Write a JSON array to stdout")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", args.package):
        parser.error("Expected a Debian package name")
    try:
        entries = select(list(releases(fetch(args))), args)
        print(json.dumps(entries, indent=2, ensure_ascii=False) if args.json else formatted(entries))
        return 0
    except (OSError, EOFError, subprocess.SubprocessError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Rank locally available APT packages. Never fetch, install, or run a package."""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

# Prefer general-purpose applications to their plugins and development packages.
# Names are hints, not results. Each hit must exist in the local APT index.
TOPICS = {
    "web server": ("nginx", "apache2", "caddy", "lighttpd"),
    "image editor": ("gimp", "krita", "pinta"),
    "text editor": ("nano", "vim", "mousepad", "gedit"),
    "web browser": ("firefox", "chromium", "epiphany-browser"),
    "postgresql": ("postgresql", "postgis"),
    "video player": ("vlc", "mpv", "totem"),
    "c++ compiler": ("g++", "clang"),
}
SYNONYMS = {
    "http server": "web server", "webserver": "web server",
    "photo editor": "image editor", "edit photos": "image editor",
    "edit images": "image editor", "photo editing": "image editor",
    "edit text": "text editor", "browser": "web browser",
    "postgres": "postgresql", "pgsql": "postgresql",
    "play videos": "video player", "media player": "video player",
    "compile c++": "c++ compiler",
}
FILLER = set("a an the i need want would like to for please me find show search "
             "tool tools app apps application software package packages that can "
             "something with on linux ubuntu".split())
TOKEN = re.compile(r"[a-z0-9][a-z0-9+.-]*")


@dataclass(frozen=True)
class Package:
    name: str
    section: str
    summary: str


def local_packages():
    import apt_pkg  # System python3-apt. Keep ranking and tests independent of it.

    apt_pkg.init()
    cache = apt_pkg.Cache(None)
    policy = apt_pkg.Policy(cache)
    records = apt_pkg.PackageRecords(cache)
    seen = set()
    for pkg in cache.packages:
        if pkg.name in seen:
            continue
        version = policy.get_candidate_ver(pkg)
        if not version:
            continue  # Virtual package or unavailable version
        seen.add(pkg.name)
        description = version.translated_description
        summary = ""
        if description and description.file_list and records.lookup(description.file_list[0]):
            summary = records.short_desc
        yield Package(pkg.name, (version.section or "").split("/")[-1], summary)


def corrections(word):
    """Generate one edit, including adjacent transpositions, for indexed lookup."""
    for i in range(len(word) + 1):
        left, right = word[:i], word[i:]
        if right:
            yield left + right[1:]
        if len(right) >= 2:
            yield left + right[1] + right[0] + right[2:]
        for char in "abcdefghijklmnopqrstuvwxyz0123456789+-.":
            yield left + char + right
            if right:
                yield left + char + right[1:]


def intent(query, names):
    parts = re.split(r"\b(?:without|excluding|except|not)\b", query.lower(), maxsplit=1)
    positive, negative = parts[0], parts[1] if len(parts) > 1 else ""
    excluded = [w for w in TOKEN.findall(negative) if w not in {"and", "or", "the"}]
    words = [w.rstrip(".") for w in TOKEN.findall(positive)]
    direct = " ".join(words)
    if direct in names:
        return direct, [], excluded
    terms = [w for w in words if w not in FILLER]
    if not terms:
        raise ValueError("provide a package name or description")
    phrase = " ".join(terms)
    if phrase in names:
        return phrase, [], excluded
    topic = SYNONYMS.get(phrase, phrase)
    if topic in TOPICS:
        return topic, [], excluded
    # Prefer an application's common alias over an equally close unrelated name.
    suggestions = []
    if len(terms) == 1 and 4 <= len(phrase) <= 64:
        variants = set(corrections(phrase))
        aliases = sorted({SYNONYMS[w] for w in variants.intersection(SYNONYMS)})
        suggestions = [w for w in aliases if w in names]
        suggestions.extend(sorted(variants.intersection(names) - set(suggestions)))
        if suggestions:
            phrase = suggestions[0]
    return phrase, suggestions[:3], excluded


def search(packages, query, category=None, limit=10):
    """Return suggestions and (package, reason) pairs, with stable tie-breaking."""
    candidates = {p.name: p for p in packages
                  if not category or p.section.casefold() == category.casefold()}
    phrase, suggestions, excluded = intent(query, candidates.keys())
    preferred = TOPICS.get(phrase, ())
    terms = phrase.split()
    hits = []
    for name, pkg in candidates.items():
        if any(word in name for word in excluded):
            continue
        if name == phrase:
            score, reason = 100, "name"
        elif name in preferred:
            score, reason = 95 - preferred.index(name), phrase
        elif name in suggestions:
            score, reason = 85, "similar name"
        elif name.startswith(phrase):
            score, reason = 75, "prefix"
        else:
            text = name + " " + pkg.summary.lower()
            if not all(word in text for word in terms):
                continue
            score = 40 + 10 * (phrase in text) + 10 * (phrase in name)
            reason = "keywords"
        hits.append((-score, len(name), name, pkg, reason))
    return suggestions, [(p, why) for _, _, _, p, why in sorted(hits)[:limit]]


def history_path():
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return root / "cx" / "package-search.history"


def history(path, query=None):
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    if query is None:
        return lines
    entry = " ".join(query.split())
    lines = [entry] + [line for line in lines if line != entry][:49]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="*")
    parser.add_argument("--category", help="APT section, e.g. graphics or web")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--remember", action="store_true", help="save this query locally")
    parser.add_argument("--history", action="store_true", help="list saved searches and exit")
    args = parser.parse_args(argv)
    if args.history:
        for line in history(history_path()):
            print(line)
        return 0
    if not args.query or args.limit < 1:
        parser.error("supply a query and a positive limit")
    query = " ".join(args.query)
    suggestions, hits = search(local_packages(), query, args.category, args.limit)
    if suggestions:
        print("Did you mean: " + ", ".join(suggestions) + "?")
    for rank, (pkg, why) in enumerate(hits, 1):
        print(f"{rank}. {pkg.name} [{pkg.section}, {why}] {pkg.summary}")
    if not hits:
        print("No matches in the local package index.")
    if args.remember:
        history(history_path(), query)
    return 0 if hits else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ImportError, OSError, ValueError) as exc:
        sys.exit(str(exc))

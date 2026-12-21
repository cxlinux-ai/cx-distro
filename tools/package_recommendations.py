"""Opt-in recommendations for successful CX package transactions."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path

# Each hint is (candidate, context, reason). APT has the final say on availability.
RELATED = {
    "nodejs": [
        ("npm", "general", "Node package manager"),
        ("nodejs-doc", "dev", "Node API documentation"),
        ("yarnpkg", "dev", "alternative package manager"),
    ],
    "python3": [
        ("python3-venv", "general", "isolated Python environments"),
        ("python3-dev", "dev", "headers for building Python extensions"),
        ("python3-pip", "dev", "Python package installer"),
        ("gunicorn", "server", "WSGI server"),
    ],
    "git": [
        ("git-lfs", "dev", "large file support"),
        ("git-doc", "dev", "offline Git documentation"),
        ("gitweb", "server", "browse Git repositories over HTTP"),
    ],
    "curl": [("jq", "general", "inspect JSON responses")],
    "nginx": [
        ("nginx-doc", "dev", "local web server documentation"),
        ("python3-certbot-nginx", "server", "manage TLS certificates"),
    ],
}
LIMITS = {"off": 0, "low": 1, "normal": 3, "high": 5}
NAME = re.compile(r"[a-z0-9][a-z0-9+.-]*[a-z0-9+]")


def _names(packages: Iterable[str]) -> set[str]:
    bare = {entry.partition("@")[0].partition(":")[0] for entry in packages}
    return {name for name in bare if NAME.fullmatch(name)}


def _record(
    db: sqlite3.Connection, current: set[str], context: str = "general"
) -> Counter[str]:
    """Count a companion once per earlier overlapping plan in this context."""
    counts: Counter[str] = Counter()
    with db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS installs (id INTEGER PRIMARY KEY, "
            "context TEXT NOT NULL, names TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS choices (context TEXT, name TEXT, accepted INTEGER,"
            " PRIMARY KEY (context, name))"
        )
        # The write serializes concurrent updates. Don't hold a lock while prompting.
        row = db.execute(
            "INSERT INTO installs (context, names) VALUES (?, ?)",
            (context, " ".join(sorted(current))),
        )
        db.execute("DELETE FROM installs WHERE id <= ? - 100", (row.lastrowid,))
        for (names,) in db.execute(
            "SELECT names FROM installs WHERE id < ? AND context = ?",
            (row.lastrowid, context),
        ):
            previous = set(names.split())
            if previous & current:
                counts.update(previous - current)
    return counts


def _rank(db: sqlite3.Connection, current: set[str], context: str) -> dict[str, str]:
    counts = _record(db, current, context)
    choices = dict(
        db.execute("SELECT name, accepted FROM choices WHERE context = ?", (context,))
    )
    scores = Counter({name: min(count, 6) for name, count in counts.items()})
    reasons = {
        name: f"{n} shared local install{'s' if n != 1 else ''}"
        for name, n in counts.items()
    }
    for source in sorted(current):
        for name, role, reason in RELATED.get(source, ()):
            if role in ("general", context):
                scores[name] += 3 if role == "general" else 5
                reasons.setdefault(name, reason)
    if not scores:
        # Cold start for packages outside the small set of contextual hints.
        metadata = _apt_cache(["show", "--no-all-versions", *sorted(current)[:64]])
        for line in re.sub(r"\n[ \t]+", " ", metadata).splitlines():
            field, _, value = line.partition(":")
            if field in ("Recommends", "Suggests"):
                for name in map(str.strip, value.split(",")):
                    # Leave alternatives and version constraints to the resolver.
                    if NAME.fullmatch(name):
                        scores[name] += 2 if field == "Recommends" else 1
                        reasons[name] = f"APT {field.lower()}"
    for name in list(scores):
        if name in current or not NAME.fullmatch(name) or choices.get(name) == 0:
            del scores[name]
        elif choices.get(name):
            scores[name] += 8
            reasons[name] += ", accepted previously"
    return {
        name: reasons[name] for name in sorted(scores, key=lambda n: (-scores[n], n))
    }


def _apt_cache(args: list[str]) -> str:
    return subprocess.run(
        ["apt-cache", *args],
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "LC_ALL": "C"},
        timeout=10,
    ).stdout


def _available(candidates: list[str]) -> set[str]:
    """Require both an absent installed version and an actual APT candidate."""
    available = set()
    package = None
    absent = False
    for line in _apt_cache(["policy", *candidates]).splitlines():
        if line and not line[0].isspace():
            package = line.removesuffix(":")
            absent = False
        elif line.strip().startswith("Installed:"):
            absent = line.split(":", 1)[1].strip() == "(none)"
        elif absent and line.strip().startswith("Candidate:"):
            version = line.split(":", 1)[1].strip()
            if package in candidates and version not in ("", "(none)"):
                available.add(package)
    return available


def _rerank(model: str, context: str, names: list[str]) -> list[str]:
    """Use LangChain with an existing Ollama model only on explicit request."""
    try:
        from langchain_ollama import ChatOllama
        from langsmith import tracing_context

        chat = ChatOllama(
            model=model,
            base_url="http://127.0.0.1:11434",
            format="json",
            reasoning=False,
            temperature=0,
            num_predict=512,
            client_kwargs={"timeout": 5, "trust_env": False},
        )
        with tracing_context(enabled=False):
            reply = chat.invoke(
                "Rank these Debian packages for a " + context + " environment. "
                'Return only JSON {"order": [...]} with every name exactly once. '
                + json.dumps(names)
            )
        order = json.loads(reply.content)["order"]
        if isinstance(order, list) and sorted(order) == sorted(names):
            return order
        reason = "invalid order"
    except Exception as exc:  # noqa: BLE001 - optional providers raise their own exceptions
        reason = type(exc).__name__
    print(f"Using local ranking ({reason}).", file=sys.stderr)
    return names


def _offer(db: sqlite3.Connection, names: list[str], context: str) -> None:
    try:
        answer = (
            input("Install recommendations? [y/N or listed package names]: ")
            .strip()
            .lower()
        )
    except EOFError:
        return
    if not answer:
        # An empty answer skips once, without inferring a lasting preference.
        return
    declined = answer in ("n", "no")
    if not declined:
        if answer not in ("y", "yes"):
            selected = set(answer.split())
            if not selected.issubset(names):
                print("Unknown selection. Skipping recommendations.", file=sys.stderr)
                return
            names = [name for name in names if name in selected]
        # Simulate exactly the chosen subset. Available packages can conflict
        # with each other or require removing an existing package.
        plan = ["install", "--no-remove", *names]
        try:
            subprocess.run(
                ["apt-get", "--simulate", *plan],
                check=True,
                capture_output=True,
                timeout=10,
            )
        except subprocess.CalledProcessError:
            print(
                "APT could not resolve that selection without removals. "
                "No recommendations installed.",
                file=sys.stderr,
            )
            return
        subprocess.run(["apt-get", *plan], check=True)
        # APT can return success in simulation or download-only mode. dpkg-query
        # returns 1 for missing names but still prints the packages it found.
        result = subprocess.run(
            ["dpkg-query", "-W", r"-f=${Package}\t${db:Status-Status}\n", "--", *names],
            check=False,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        if result.returncode not in (0, 1):
            return
        installed = {
            line.split("\t", 1)[0]
            for line in result.stdout.splitlines()
            if line.endswith("\tinstalled")
        }
        names = [name for name in names if name in installed]
    with db:
        db.executemany(
            "INSERT OR REPLACE INTO choices (context, name, accepted) VALUES (?, ?, ?)",
            [(context, name, int(not declined)) for name in names],
        )


def after_install(
    packages: Iterable[str],
    *,
    level: str = "normal",
    context: str = "general",
    model: str | None = None,
    interactive: bool = True,
    state: Path | None = None,
) -> None:
    """Record one successful transaction, then offer optional follow-up packages."""
    limit = LIMITS[level]
    current = _names(packages)
    if not limit or not current:
        return
    state = state or Path.home() / ".local/state/cx/recommendations.sqlite3"
    try:
        state.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        state.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(state)) as db:
            ranked = _rank(db, current, context)
            if not ranked:
                return
            candidates = list(ranked)[:64]
            available = _available(candidates)
            names = [name for name in candidates if name in available][:10]
            if not names:
                return
            if model and len(names) > 1:
                names = _rerank(model, context, names)
            names = names[:limit]
            print("Recommended packages:")
            for name in names:
                print(f"  - {name} ({ranked[name]})")
            if (
                interactive
                and sys.stdin.isatty()
                and sys.stdout.isatty()
                and os.environ.get("DEBIAN_FRONTEND") != "noninteractive"
            ):
                _offer(db, names, context)
    except KeyboardInterrupt:
        print("\nRecommendations cancelled.", file=sys.stderr)
    except (OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"Optional recommendation step failed: {exc}", file=sys.stderr)

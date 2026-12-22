#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Compare APT alternatives without changing the installed system."""

from __future__ import annotations

import argparse
import difflib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys


# Prefer a functional replacement to a spelling match for common requests.
CAPABILITY = {"apache-server": "httpd", "web-server": "httpd", "mail-server": "mail-transport-agent"}
COMMON_NAMES = {"apache": "apache2", "postgres": "postgresql", "node": "nodejs", "python": "python3"}
NAME = r"[a-z0-9][a-z0-9.+-]+(?::[a-z0-9][a-z0-9-]*)?"
SPEC = re.compile(NAME + r"(?:=[0-9][A-Za-z0-9.+:~_-]*)?")


def simulate(package, companions):
    """Use the actual APT resolver, retaining the full set of co-install requirements."""
    result = subprocess.run(
        ["apt-get", "--simulate", "--no-remove", "install", package, *companions],
        env={**os.environ, "LC_ALL": "C"}, capture_output=True, text=True, timeout=20,
    )
    if result.returncode:
        return None
    return sum(line.startswith("Inst ") for line in result.stdout.splitlines())


def load_ratings(path: Path | None):
    if not path:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("ratings must be a JSON object keyed by package")
    for name, rating in data.items():
        if type(rating) not in (int, float) or not 0 <= rating <= 5:
            raise ValueError(f"invalid 0–5 rating for {name}")
    return data


def options(cache, request, companions, ratings, check=simulate):
    """Return compatible versions, including an installed provider APT could keep."""
    if not re.fullmatch(NAME, request) or request.endswith("-"):
        raise ValueError("expected a Debian package or virtual package name")
    if any(not SPEC.fullmatch(arg) or arg.endswith("-") for arg in companions):
        raise ValueError("expected a companion package name or name=version")

    exact = cache[request] if request in cache else None
    if exact and (exact.candidate or exact.installed) and check(request, companions) is not None:
        return None

    capability = CAPABILITY.get(request, request)
    providers = cache.get_providing_packages(capability, candidate_only=False, include_nonvirtual=True)
    rows = []
    seen = set()

    def consider(pkg, version, reason, relevance=1.0):
        if not version or pkg.name == request or (pkg.name, version.version) in seen:
            return
        seen.add((pkg.name, version.version))
        spec = f"{pkg.name}={version.version}"
        changes = check(spec, companions)
        if changes is None:
            return
        rows.append({
            "package": spec,
            "reason": reason,
            "relevance": relevance,
            "summary": version.summary,
            "rating": ratings.get(pkg.name),
            "changes": changes,
            "installed": bool(pkg.installed and version.version == pkg.installed.version),
        })

    for pkg in providers:
        # Reverse Provides includes old releases. Check the version we actually
        # propose, and simulate that very version instead of the bare name.
        for version in (pkg.installed, pkg.candidate):
            if version and capability in version.provides:
                consider(pkg, version, f"provides {capability}")

    if not rows and not providers:
        aliases = difflib.get_close_matches(request, COMMON_NAMES, n=1, cutoff=0.88)
        if aliases and COMMON_NAMES[aliases[0]] in cache:
            pkg = cache[COMMON_NAMES[aliases[0]]]
            consider(pkg, pkg.candidate, f"common name: {aliases[0]}")
        names = difflib.get_close_matches(request, cache.keys(), n=6, cutoff=0.8)
        for name in names:
            pkg = cache[name]
            similarity = difflib.SequenceMatcher(None, request, name).ratio()
            consider(pkg, pkg.candidate, "similar name only", similarity)

    return sorted(rows, key=lambda r: (
        not r["installed"], -r["relevance"], -(r["rating"] if r["rating"] is not None else -1),
        not r["package"].startswith(request.split("-")[0]),
        r["changes"], r["package"],
    ))


def prefer_model(rows, model, goal):
    """Let a local Ollama model promote one verified option, never invent a package."""
    choices = [{k: r[k] for k in ("package", "summary", "reason", "changes")} for r in rows]
    prompt = ("Select an option for the user's goal. Reply as JSON with key 'package' "
              "equal to a complete package=version string from these choices.\n"
              + json.dumps({"goal": goal, "choices": choices}))
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=15)
    try:
        conn.request("POST", "/api/generate", json.dumps({
            "model": model, "prompt": prompt, "format": "json", "stream": False,
        }), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return False
        choice = json.loads(json.loads(response.read())["response"])["package"]
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return False
    finally:
        conn.close()
    for i, row in enumerate(rows):
        if row["package"] == choice:
            rows.insert(0, rows.pop(i))
            return True
    return False


def main(argv=None, cache=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package")
    parser.add_argument("--with-package", action="append", default=[], metavar="NAME[=VERSION]")
    parser.add_argument("--ratings", type=Path, help="local JSON ratings from 0 to 5")
    parser.add_argument("--model", help="opt in to a locally installed Ollama model")
    parser.add_argument("--goal", help="what the replacement should do")
    args = parser.parse_args(argv)
    try:
        if cache is None:
            import apt
            cache = apt.Cache(memonly=True)
        rows = options(cache, args.package, args.with_package, load_ratings(args.ratings))
        if rows is None:
            print(f"{args.package} is already available for this plan.")
            return 0
        if not rows:
            print(f"No compatible alternatives found for {args.package}.")
            return 1
        print(f"{args.package} is unavailable for this plan. APT simulation passed for:")
        if args.model and not prefer_model(rows, args.model, args.goal or args.package):
            print("No usable local model choice. Keeping the APT ranking.", file=sys.stderr)
        for row in rows:
            rating = f"{row['rating']}/5" if row["rating"] is not None else "unrated"
            action = "keep installed" if row["installed"] else "candidate"
            print(f"{row['package']} ({action}, {row['reason']})")
            print(f"  {row['summary']} | {rating} | {row['changes']} installs/upgrades")
        return 0
    except ImportError:
        print("Use the system Python with python3-apt installed.", file=sys.stderr)
    except (ValueError, OSError, SystemError, subprocess.TimeoutExpired) as exc:
        print(f"Cannot check alternatives: {exc}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

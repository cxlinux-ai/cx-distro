#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Preview and run registry installs with npm, pip, RubyGems, Cargo and Go."""

from __future__ import annotations

import argparse
import re
import shlex
import shutil
import subprocess
import sys


NAMES = {
    "npm": r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*",
    "pip": r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?",
    "gem": r"[A-Za-z0-9][A-Za-z0-9._-]*",
    "cargo": r"[A-Za-z0-9][A-Za-z0-9_-]*",
    "go": r"[a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)+(?:/[A-Za-z0-9][A-Za-z0-9._~-]*)+",
}


def install_command(spec):
    ecosystem, _, target = spec.partition(":")
    if ecosystem not in NAMES:
        raise ValueError(f"Unknown ecosystem in {spec!r}. Choose from {', '.join(NAMES)}")
    name, separator, version = target.rpartition("@")
    if not separator or not name:  # A leading @ belongs to an npm scope.
        name, version = target, None
    if not re.fullmatch(NAMES[ecosystem], name):
        raise ValueError(f"Invalid {ecosystem} package name: {name!r}")
    if version is not None:
        pattern = r"v[0-9][A-Za-z0-9.+-]*" if ecosystem == "go" else r"[0-9][A-Za-z0-9.+_-]*"
        if not re.fullmatch(pattern, version):
            raise ValueError(f"Invalid {ecosystem} version: {version!r}")

    if ecosystem == "npm":
        return ["npm", "install", "--", target]
    if ecosystem == "pip":
        requirement = name + ("==" + version if version else "")
        return [sys.executable, "-m", "pip", "install", requirement]
    if ecosystem == "gem":
        return ["gem", "install", name] + (["--version", version] if version else [])
    if ecosystem == "cargo":
        return ["cargo", "install", name] + (["--version", "=" + version] if version else [])
    return ["go", "install", name + "@" + (version or "latest")]


def main(argv=None, *, runner=subprocess.run, which=shutil.which):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packages", nargs="+", metavar="ECOSYSTEM:NAME[@VERSION]")
    parser.add_argument("--apply", action="store_true", help="Run the plan (default: preview only)")
    parser.add_argument("--recover-to", metavar="DIR", help="Stage one pinned pip install under DIR")
    parser.add_argument("--wheelhouse", metavar="DIR", help="Trusted directory of release wheels")
    parser.add_argument("--fallback-wheels", metavar="DIR", help="Independent backup wheelhouse")
    args = parser.parse_args(argv)
    try:
        commands = [install_command(spec) for spec in args.packages]
        if any(x is not None for x in (args.recover_to, args.wheelhouse, args.fallback_wheels)):
            if (len(commands) != 1 or not args.packages[0].startswith("pip:")
                    or "==" not in commands[0][-1] or not args.recover_to or not args.wheelhouse):
                raise ValueError("Recovery needs one pip:NAME@VERSION, --recover-to and --wheelhouse")
            if __package__:
                from .pip_recovery import recover
            else:
                from pip_recovery import recover
            return recover(commands[0][-1], args.recover_to, args.wheelhouse,
                           args.fallback_wheels, apply=args.apply, runner=runner)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2

    for command in commands:
        print(shlex.join(command), flush=True)
    if not args.apply:
        return 0

    # Check the whole plan before the first install. Managers keep their own
    # working directory, environment, prompts and dependency resolution.
    for command in commands:
        if which(command[0]) is None:
            print(f"Missing executable: {command[0]}", file=sys.stderr)
            return 2
    if any(spec.startswith("pip:") for spec in args.packages):
        try:
            runner([sys.executable, "-m", "pip", "--version"], check=True)
        except (OSError, subprocess.CalledProcessError) as error:
            print(f"Cannot run pip for {sys.executable}: {error}", file=sys.stderr)
            return 2

    for spec, command in zip(args.packages, commands):
        try:
            runner(command, check=True)
        except (OSError, subprocess.CalledProcessError) as error:
            print(f"Failed to install {spec}: {error}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Install side-by-side Python environments and select them per project."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

if __package__:
    from .ecosystem_install import install_command
else:
    from ecosystem_install import install_command


def parse(spec: str, *, require_version: bool = True) -> tuple[str, str]:
    """Keep the ecosystem installer's exact-version syntax and normalize PyPI aliases."""
    family, separator, version = spec.partition("@")
    if (require_version or separator) and not version:
        raise ValueError(f"expected python@X.Y or pip:NAME@VERSION, got {spec!r}")
    if family == "python":
        if version and not re.fullmatch(r"3\.[0-9]+", version):
            raise ValueError(
                "Python requires an exact major.minor pair, e.g. python@3.11"
            )
    elif family.startswith("pip:"):
        install_command(
            spec
        )  # Reject URLs, options, paths and unpinned version ranges.
        if version.endswith("."):
            raise ValueError("package version cannot end with a dot")
        name = re.sub(r"[-_.]+", "-", family[4:].lower())
        family = f"pip:{name}"
    else:
        raise ValueError("supported package families are python and pip:NAME")
    return family, version


def env_dir(root: Path, family: str, version: str) -> Path:
    return root / "envs" / family.replace(":", "-") / version


def bin_dir(prefix: Path) -> Path:
    return prefix / ("Scripts" if os.name == "nt" else "bin")


def interpreter(prefix: Path) -> Path:
    return bin_dir(prefix) / ("python.exe" if os.name == "nt" else "python")


def child_env(prefix: Path) -> dict[str, str]:
    env = os.environ.copy()
    for key in ("PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE"):
        env.pop(key, None)
    env["PYTHONNOUSERSITE"] = "1"
    env["VIRTUAL_ENV"] = str(prefix)
    env["PATH"] = os.pathsep.join([str(bin_dir(prefix)), env.get("PATH", os.defpath)])
    return env


def install(root: Path, spec: str, python: str | None, wheelhouse: Path | None) -> Path:
    family, version = parse(spec)
    target = env_dir(root, family, version)
    if (target / ".cx-ready").is_file() and interpreter(target).is_file():
        return target

    if family == "python":
        current = f"{sys.version_info.major}.{sys.version_info.minor}"
        python = python or (
            sys.executable if version == current else f"python{version}"
        )
        actual = subprocess.check_output(
            [python, "-I", "-c", "import sys; print('%s.%s' % sys.version_info[:2])"],
            text=True,
        ).strip()
        if actual != version:
            raise ValueError(f"{python} provides Python {actual}, expected {version}")

    # Venv entry points embed absolute paths. Build at the final path, publish
    # only on success, and never overwrite an existing or in-progress install.
    target.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir()
    try:
        subprocess.run(
            [python or sys.executable, "-I", "-m", "venv", str(target)], check=True
        )
        if family != "python":
            command = install_command(f"{family}@{version}")
            command[0] = str(interpreter(target))
            command.insert(3, "--isolated")
            command += [
                "--disable-pip-version-check",
                "--only-binary=:all:",
                "--no-input",
            ]
            if wheelhouse:
                command += ["--no-index", "--find-links", str(wheelhouse.resolve())]
            subprocess.run(command, env=child_env(target), check=True)
        (target / ".cx-ready").touch()
    except BaseException:
        # Only the directory exclusively created by this invocation is ours.
        if (
            target.resolve().parent == target.parent.resolve()
            and not target.is_symlink()
        ):
            shutil.rmtree(target)
        raise
    return target


def installed(root: Path, family: str, version: str) -> Path:
    prefix = env_dir(root, family, version)
    if not (prefix / ".cx-ready").is_file() or not interpreter(prefix).is_file():
        raise ValueError(f"{family}@{version} is not installed. Run install first.")
    return prefix


def project_key(directory: Path) -> str:
    if not directory.is_dir():
        raise ValueError(f"not a project directory: {directory}")
    return os.path.normcase(str(directory.resolve()))


def select(db: sqlite3.Connection, family: str, cwd: Path) -> str:
    for location in (cwd, *cwd.parents, None):
        key = project_key(location) if location else ""
        row = db.execute(
            "SELECT version FROM pins WHERE family = ? AND project = ?", (family, key)
        ).fetchone()
        if row:
            return row[0]
    raise ValueError(f"no selection for {family}. Run use or specify an exact version.")


def run(prefix: Path, command: list[str]) -> int:
    if not command:
        command = ["python"]
    name = command[0]
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*", name):
        raise ValueError("supply an environment command name without a path")
    executable = bin_dir(prefix) / name
    if os.name == "nt" and not name.lower().endswith(".exe"):
        executable = executable.with_name(name + ".exe")
    if not executable.is_file():
        raise ValueError(f"{name} is absent from {prefix}")
    return subprocess.run(
        [str(executable), *command[1:]], env=child_env(prefix), check=False
    ).returncode


def dispatch(args, db: sqlite3.Connection) -> int:
    root = args.root.resolve()
    db.execute(
        "CREATE TABLE IF NOT EXISTS pins (family TEXT, project TEXT, version TEXT,"
        " PRIMARY KEY(family, project))"
    )
    if args.action == "install":
        for spec in args.specs:
            print(install(root, spec, args.python, args.wheelhouse))
    elif args.action == "versions":
        family, version = parse(args.family, require_version=False)
        if version:
            raise ValueError("versions expects a package family without a version")
        for item in sorted(env_dir(root, family, "").glob("*/.cx-ready")):
            if interpreter(item.parent).is_file():
                print(f"{family}@{item.parent.name} {item.parent}")
    elif args.action == "run":
        family, version = parse(args.spec, require_version=False)
        version = version or select(db, family, Path.cwd())
        return run(installed(root, family, version), args.command)
    elif args.action == "migrate":
        family, old = parse(args.source)
        other, new = parse(args.destination)
        if family != other or old == new:
            raise ValueError("migration requires two different versions of one package")
        installed(root, family, new)
        with db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT project FROM pins WHERE family=? AND version=? ORDER BY project",
                (family, old),
            ).fetchall()
            for (project,) in rows:
                print(f"{project or '[default]'}: {family}@{old} -> {family}@{new}")
            if args.apply:
                db.execute(
                    "UPDATE pins SET version=? WHERE family=? AND version=?",
                    (new, family, old),
                )
            print(
                f"{len(rows)} selection(s) "
                + ("updated" if args.apply else "would change")
            )
    else:
        project = project_key(args.directory) if args.action == "project" else ""
        if args.action == "project" and args.operation == "clear":
            family, version = parse(args.spec, require_version=False)
            if version:
                raise ValueError("clear expects a package family without a version")
            with db:
                db.execute(
                    "DELETE FROM pins WHERE family=? AND project=?", (family, project)
                )
        else:
            family, version = parse(args.spec)
            installed(root, family, version)
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO pins VALUES (?, ?, ?)",
                    (family, project, version),
                )
            print(f"{project or '[default]'}: {family}@{version}")
    return 0


def main(argv=None) -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--root", type=Path, default=Path.home() / ".local/share/cx/versions"
    )
    commands = cli.add_subparsers(dest="action", required=True)
    add = commands.add_parser("install", help="create isolated environments")
    add.add_argument("specs", nargs="+")
    add.add_argument(
        "--python", help="existing interpreter for the virtual environment"
    )
    add.add_argument(
        "--wheelhouse", type=Path, help="use only local wheels, without an index"
    )
    commands.add_parser("versions", help="list installed versions").add_argument(
        "family"
    )
    commands.add_parser("use", help="choose the fallback version").add_argument("spec")
    pin = commands.add_parser(
        "project", help="override a selection in this directory tree"
    )
    pin.add_argument("operation", choices=("set", "clear"))
    pin.add_argument("directory", type=Path)
    pin.add_argument("spec")
    launch = commands.add_parser(
        "run", help="run a command in the selected environment"
    )
    launch.add_argument("spec")
    launch.add_argument("command", nargs=argparse.REMAINDER)
    move = commands.add_parser(
        "migrate", help="preview a change to project and default selections"
    )
    move.add_argument("source")
    move.add_argument("destination")
    move.add_argument("--apply", action="store_true")
    args = cli.parse_args(argv)
    try:
        args.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(args.root / "pins.sqlite3")) as db:
            return dispatch(args, db)
    except (OSError, ValueError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

# SPDX-License-Identifier: BUSL-1.1
"""Stage a pinned CX pip package in a new environment before switching current."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import venv


def diagnose(output):
    text = output.lower()
    for cause, hints in (
        ("local storage", ("no space left", "permission denied", "read-only file system")),
        ("integrity check", ("do not match the hashes", "hash mismatch", "badzipfile")),
        ("interrupted read", ("timeout", "timed out", "connection reset", "input/output error")),
        ("dependencies", ("no matching distribution", "could not find a version", "resolutionimpossible",
                          "has requirement", "which is not installed")),
    ):
        if any(hint in text for hint in hints):
            return cause
    if "wheel" in text and "is invalid" in text:
        return "integrity check"
    return "unrecognized failure"


def _attempt(env, requirement, source, runner):
    venv.EnvBuilder(symlinks=True).create(env)
    pip = [sys.executable, "-m", "pip", "--python", str(env / "bin/python"),
           "--disable-pip-version-check", "--no-input", "--no-cache-dir"]
    install = ["install", "--no-index", "--find-links", str(source), "--only-binary=:all:",
               "--retries", "0", requirement]
    # Never let PIP_TARGET, PIP_PREFIX or a user pip.conf redirect a staged install.
    clean = {key: value for key, value in os.environ.items()
             if not key.startswith(("PIP_", "PYTHON")) and key != "VIRTUAL_ENV"}
    clean["PIP_CONFIG_FILE"] = os.devnull
    for action in (install, ["check"]):
        try:
            result = runner(pip + action, cwd=env, env=clean, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace", timeout=120)
        except subprocess.TimeoutExpired:
            return "interrupted read"
        if result.returncode:
            return diagnose(result.stdout)
    return None


def recover(requirement, directory, primary, backup, *, apply, runner):
    root = Path(directory).resolve()
    sources = [Path(primary).resolve()]
    if backup is not None:
        if not backup:
            raise ValueError("Empty backup wheelhouse")
        sources.append(Path(backup).resolve())
    if len(set(sources)) != len(sources) or not all(path.is_dir() for path in sources):
        raise ValueError("Choose distinct existing wheelhouse directories")
    current = root / "current"
    print(f"Stage {requirement} using {', '.join(map(str, sources))} and switch {current}", flush=True)
    if not apply:
        return 0
    if not sys.platform.startswith("linux"):
        raise ValueError("Staged installs require Linux")
    import fcntl

    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return _locked(root, current, requirement, sources, runner)
        finally:
            os.close(fd)
    except OSError as exc:
        print(f"Staging failed ({exc}). Current environment unchanged.", file=sys.stderr)
        return 1


def _locked(root, current, requirement, sources, runner):
    record = {"package": requirement, "sources": list(map(str, sources))}
    if current.is_symlink() or current.exists():
        if (not current.is_symlink() or current.resolve().parent != root
                or not (current / ".cx-source").is_file()):
            raise ValueError("Expected a managed current symlink; choose a dedicated directory")
        # The hint only changes order among this invocation's explicit sources.
        if len(sources) == 2 and (current / ".cx-source").read_text() == json.dumps(dict(record, used=1)):
            print("Previous recovery succeeded on the backup. Trying it first.", flush=True)
            sources = sources[::-1]

    for source in sources:
        for attempt in range(2):
            env = Path(tempfile.mkdtemp(prefix="release-", dir=root))
            try:
                cause = _attempt(env, requirement, source, runner)
                if not cause:
                    used = record["sources"].index(str(source))
                    (env / ".cx-source").write_text(json.dumps(dict(record, used=used)))
                    # Move the link, never the venv. Console scripts keep valid shebangs.
                    link = env / ".next"
                    link.symlink_to(env.name)
                    os.replace(link, current)
                    print(f"Activated {current} from {source}")
                    return 0
            finally:
                if not current.is_symlink() or os.readlink(current) != env.name:
                    shutil.rmtree(env)
            print(f"{source}: {cause}", file=sys.stderr)
            if cause in ("local storage", "unrecognized failure"):
                print("Stopped. Current environment unchanged.", file=sys.stderr)
                return 1
            if cause == "dependencies" or attempt:
                break
            print("Retrying with a clean environment and a fresh wheel read.", flush=True)
        if source != sources[-1]:
            print("Switching wheelhouse and resolving dependencies again.", flush=True)
    print("Recovery exhausted. Current environment unchanged.", file=sys.stderr)
    return 1

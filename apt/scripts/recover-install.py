#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Preview or recover an additive APT install on a dedicated Debian system."""

from __future__ import annotations

import argparse
from email.parser import Parser
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
from tempfile import NamedTemporaryFile, TemporaryDirectory

NAME = r"[a-z0-9][a-z0-9.+-]*[a-z0-9]"
VERSION = r"[0-9][0-9a-zA-Z.+:~-]*"
INSTALL = ["--no-upgrade", "--no-remove", "--no-install-recommends", "-o", "APT::Install-Suggests=false"]
RETRYABLE = {"checksum", "download", "dependencies"}
CATEGORIES = RETRYABLE | {"trust", "lock", "space", "package maintainer script failed"}


class Failure(Exception):
    """An APT or dpkg diagnostic category, without repository URLs or credentials."""

    dependency = None


def diagnose(log):
    # Package names and mirror URIs (e.g. ca-certificates) are not trust diagnostics.
    log = re.sub(r"\b[a-z][a-z0-9+.-]*:/\S+", "", log.lower())
    if re.search(r"(?<![\w.+-])certificates?\b", log):
        return "trust"
    for kind, hints in (
        ("trust", ("not signed", "signature", "no_pubkey", "unauthenticated")),
        ("lock", ("could not get lock", "unable to acquire", "is locked")),
        ("space", ("no space left", "not enough free space")),
        ("package maintainer script failed", ("post-installation script", "pre-installation script",
                                              "post-removal script", "pre-removal script")),
        ("checksum", ("hash sum mismatch", "unexpected size")),
        ("dependencies", ("unmet dependencies", "not installable", "no installation candidate",
                          "unable to locate package", "was not found", "cannot be installed")),
        ("download", ("failed to fetch", "temporary failure resolving", "could not connect",
                      "connection failed", "timed out", "404 not found")),
    ):
        if any(hint in log for hint in hints):
            return kind
    return "unclassified error"


def run(*command):
    proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          encoding="utf-8", errors="replace",
                          env={**os.environ, "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive"})
    if proc.returncode:
        failure = Failure(diagnose(proc.stdout))
        if str(failure) == "dependencies":
            names = set(re.findall(rf"\b(?:Pre-?)?Depends:\s+({NAME})(?=\s|$)", proc.stdout))
            if len(names) == 1:
                failure.dependency = names.pop()
        raise failure
    return proc.stdout


def snapshot():
    fmt = r"${Package}\t${Architecture}\t${Version}\t${db:Status-Status}\n"
    records = {}
    for row in run("dpkg-query", "-W", "-f=" + fmt).splitlines():
        name, arch, version, status = row.split("\t")
        records[name, arch] = (version, status)
    return records


def install_command(options, mode, targets):
    # APT merges lists from config files. Empty -o assignments do not remove inherited entries.
    with NamedTemporaryFile(mode="w", encoding="ascii", suffix=".conf") as policy:
        policy.write("#clear APT::Install-Recommends-Sections;\n")
        if mode == "--simulate":
            # APT can run this hook even on a no-change simulation of a virtual package.
            policy.write("#clear APT::Install::Post-Invoke-Success;\n")
        policy.flush()
        confirm = [] if mode == "--simulate" else ["-y"]
        return run("apt-get", "-c", policy.name, *options, *INSTALL, mode, *confirm, "install", *targets)


def preview(options, targets, before):
    log = install_command(options, "--simulate", targets)
    plan = {}
    existing = {name for name, _ in before}
    for line in log.splitlines():
        if line.startswith(("Remv ", "Purg ")):
            raise Failure("plan includes removals")
        if line.startswith("Inst "):
            match = re.match(rf"Inst ({NAME}) \(({VERSION})(?: |\))", line)
            if not match or match[1] in existing or match[1] in plan:
                raise Failure("only new, unambiguous packages are supported")
            plan[match[1]] = match[2]
        if line.startswith("Conf ") and line[5:].partition(" ")[0] not in plan:
            raise Failure("plan configures an existing package")
    for target in targets:
        name, _, pin = target.partition("=")
        if name not in plan or (pin and plan[name] != pin):
            raise Failure("target or version not found in the plan")
    print("Plan:", " ".join(f"{pkg}={ver}" for pkg, ver in plan.items()), flush=True)
    return plan


def dependency_pair(options, request, missing, before):
    """Try one exact direct dependency, verified against metadata and APT policy."""
    name, _, wanted = request.partition("=")
    if missing == name or any(pkg == missing for pkg, _ in before):
        return None
    # Only use the diagnostic to select a field. Never pass log text as a package request.
    cache = ["apt-cache", *options, "-o", "Dir::Cache::pkgcache=", "-o", "Dir::Cache::srcpkgcache="]
    record = run(*cache, "--no-all-versions", "show", request).strip()
    if "\n\n" in record:
        return None
    fields = Parser().parsestr(record)
    version = fields.get("Version", "")
    if fields.get("Package") != name or not re.fullmatch(VERSION, version) or (wanted and wanted != version):
        return None
    for clause in fields.get("Depends", "").split(","):
        match = re.fullmatch(rf"({NAME})\s*\(\s*=\s*({VERSION})\s*\)", clause.strip())
        if not match or match[1] != missing:
            continue
        dep, pin = match.groups()
        table = run(*cache, "policy", dep)
        if re.search(rf"^[ \t]+{re.escape(pin)}[ \t]+[1-9][0-9]*[ \t]*$", table, re.M):
            return (f"{name}={version}", f"{dep}={pin}")
    return None


def resolve(options, request, before):
    targets = (request,)
    try:
        plan = preview(options, targets, before)
    except Failure as error:
        if not error.dependency:
            raise
        print(f"Unmet dependency: {error.dependency}", flush=True)
        targets = dependency_pair(options, request, error.dependency, before)
        if not targets:
            raise
        print(f"Retrying with required dependency {targets[1]} in the same plan.", flush=True)
        plan = preview(options, targets, before)
    name = request.partition("=")[0]
    return (f"{name}={plan[name]}", *targets[1:]), plan


def additions(before, after, plan):
    """Never guess which packages to remove after an unexpected state change."""
    if any(after.get(key) != value for key, value in before.items()):
        raise Failure("a pre-existing package changed")
    new = {}
    for key in after.keys() - before.keys():
        name, _ = key
        version, status = after[key]
        if plan.get(name) != version or name in new:
            raise Failure("unexpected package or version")
        new[name] = status
    return new


def rollback(before, plan):
    try:
        new = additions(before, snapshot(), plan)
        if new:
            names = sorted(new)
            run("dpkg", "--no-act", "--purge", *names)
            if additions(before, snapshot(), plan) != new:
                raise Failure("package state changed")
            run("dpkg", "--purge", *names)
        if snapshot() != before or run("dpkg", "--audit").strip():
            raise Failure("package state differs from baseline")
    except (Failure, OSError, ValueError) as error:
        raise Failure(f"manual recovery required ({error}). Inspect dpkg --audit") from error
    print("Rollback verified against the original package state.", file=sys.stderr)


def apply(options, targets, before, plan):
    if preview(options, targets, before) != plan or snapshot() != before:
        raise Failure("state changed during download")
    # Never retry the mutating command. A failing maintainer script can have side effects.
    try:
        install_command(options, "--no-download", targets)
        new = additions(before, snapshot(), plan)
        if new != dict.fromkeys(plan, "installed") or run("dpkg", "--audit").strip():
            raise Failure("installation did not validate")
    except (Failure, OSError, ValueError, KeyboardInterrupt):
        rollback(before, plan)
        raise


def stage(directory, strategy, fallback, request, before, previous):
    archives = directory / "archives"
    archives.mkdir()
    archives.chmod(0o711)  # _apt needs traversal even when the caller sets umask 077.
    options = ["-o", f"Dir::Cache::archives={archives}", "-o", "Dir::Cache::pkgcache=",
               "-o", "Dir::Cache::srcpkgcache=", "-o", "Acquire::Retries=0",
               "-o", "Acquire::http::Timeout=20", "-o", "Acquire::https::Timeout=20"]
    if previous in {"download", "checksum"}:
        options += ["-o", "Acquire::http::No-Cache=true", "-o", "Acquire::https::No-Cache=true"]
    if strategy != "cached":
        lists = directory / "lists"
        lists.mkdir()
        lists.chmod(0o711)
        options += ["-o", f"Dir::State::lists={lists}"]
        if strategy == "fallback":
            suffix, content = fallback
            source = directory / ("alternative" + suffix)
            source.touch(mode=0o600, exist_ok=False)
            source.write_bytes(content)
            options += ["-o", f"Dir::Etc::sourcelist={source}", "-o", "Dir::Etc::sourceparts=-"]
        run("apt-get", *options, "--error-on=any", "update")

    targets, plan = resolve(options, request, before)
    install_command(options, "--download-only", targets)
    return options, targets, plan


def check_owned(info, directory=False):
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise Failure("expected an administrator-owned path without group or other write access")


def read_fallback(path):
    if path.suffix not in (".list", ".sources"):
        raise Failure("use an APT .list or .sources file")
    # Check the opened file, then use these exact bytes even if the path later changes.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        check_owned(os.fstat(stream.fileno()))
        data = stream.read(1024 * 1024 + 1)
    if not data or len(data) > 1024 * 1024:
        raise Failure("expected a nonempty sources file up to 1 MiB")
    if re.search(rb"(?i)\b(trusted|allow-insecure|allow-weak|allow-downgrade-to-insecure)"
                 rb"\s*[:=]", data):
        raise Failure("refusing a fallback with a trust override")
    return path.suffix, data


def recent_failure(marker):
    try:
        fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return ""
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        check_owned(info)
        if not 0 <= time.time() - info.st_mtime < 86400:
            return ""
        category = stream.read(64).decode("ascii", errors="replace").strip()
        return category if category in CATEGORIES else ""


def remember(marker, error):
    # One bounded, non-executable record per package. No diagnostic text, versions or URLs.
    category = str(error) if str(error) in CATEGORIES else "other"
    record = NamedTemporaryFile(dir=marker.parent, mode="w", encoding="ascii", delete=False)
    try:
        with record:
            record.write(category + "\n")
        os.replace(record.name, marker)
    finally:
        Path(record.name).unlink(missing_ok=True)
    return category


def recover(args, before, state_dir):
    import fcntl

    fallback = read_fallback(args.fallback) if args.fallback else None
    state_dir.mkdir(mode=0o700, exist_ok=True)
    lock = os.open(state_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        check_owned(os.fstat(lock), directory=True)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        marker = state_dir / (args.package.partition("=")[0] + ".refresh")
        previous = recent_failure(marker)
        if previous:
            print(f"Last failure for this package: {previous}", flush=True)
        strategies = ["refresh"] if previous in RETRYABLE else ["cached", "refresh"]
        if fallback:
            strategies.append("fallback")
        for strategy in strategies:
            print(f"Trying {strategy} package lists.", flush=True)
            with TemporaryDirectory(prefix="cx-apt-") as tmp:
                folder = Path(tmp)
                folder.chmod(0o711)  # Allow APT's _apt worker to reach its partial directories.
                try:
                    opts, targets, plan = stage(folder, strategy, fallback, args.package, before, previous)
                except Failure as error:
                    previous = remember(marker, error)
                    if previous not in RETRYABLE:
                        raise
                    print(f"Failed at {strategy}: {error}", file=sys.stderr)
                    continue
                try:
                    apply(opts, targets, before, plan)
                except Failure as error:
                    remember(marker, error)
                    raise
                print(f"Verified {targets[0]} using {strategy} package lists.")
                return
        raise Failure("recovery exhausted before installation. No package changes requested")
    finally:
        os.close(lock)


def is_root():
    return os.geteuid() == os.getuid() == 0


def main(argv=None, *, state_dir=Path("/var/lib/cx-install-recovery")):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", metavar="NAME[=VERSION]")
    parser.add_argument("--apply", action="store_true", help="permit downloads, install and guarded rollback")
    parser.add_argument("--fallback", type=Path, help="optional administrator-managed alternative APT sources")
    args = parser.parse_args(argv)
    if not re.fullmatch(rf"{NAME}(?:={VERSION})?", args.package) or len(args.package) > 180:
        parser.error("specify one simple package name and optional exact Debian version")
    try:
        if args.apply and not is_root():
            raise Failure("--apply requires root on the target system")
        if run("dpkg", "--audit").strip():
            raise Failure("repair existing dpkg problems before installing")
        before = snapshot()
        name, _, pin = args.package.partition("=")
        existing = [value for (pkg, _), value in before.items() if pkg == name]
        if existing:
            if len(existing) == 1 and existing[0][1] == "installed" and (not pin or existing[0][0] == pin):
                print(f"{name} is already installed.")
                return 0
            raise Failure("this tool only adds new packages")
        if args.apply:
            recover(args, before, state_dir)
        else:
            resolve([], args.package, before)
    except (Failure, OSError, ValueError, KeyboardInterrupt) as error:
        print(f"Install stopped: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

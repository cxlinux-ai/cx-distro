#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Build a trusted Debian source package as a regular user and optionally install a binary."""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PACKAGE = re.compile(r"[a-z0-9][a-z0-9.+-]+")
VERSION = re.compile(r"[0-9][0-9A-Za-z.+:~-]*")


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", metavar="SOURCE[@VERSION]", help="exact APT source package name")
    parser.add_argument("--jobs", type=int, default=1, help="parallel build jobs (default: 1)")
    parser.add_argument("--profile", action="append", default=[], help="Debian build profile (repeatable)")
    parser.add_argument("--cache-dir", type=Path, default=Path.home() / ".cache/cx/source-builds")
    parser.add_argument("--install", metavar="BINARY", help="install just this output using APT")
    parser.add_argument("--simulate", action="store_true", help="simulate the requested install without sudo")
    args = parser.parse_args(argv)
    name, sep, version = args.source.partition("@")
    if not PACKAGE.fullmatch(name) or (sep and not VERSION.fullmatch(version)):
        parser.error("expected a source name or name@exact-debian-version")
    if args.jobs < 1 or any(not PACKAGE.fullmatch(p) for p in args.profile):
        parser.error("expected a positive job count and valid build profile names")
    if args.install is not None and not PACKAGE.fullmatch(args.install):
        parser.error("expected a binary package name")
    if args.simulate and not args.install:
        parser.error("--simulate requires --install BINARY")
    return args


def output(*command, cwd=None):
    return subprocess.run(command, cwd=cwd, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def digest(path):
    with path.open("rb") as stream:
        sha = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
        return sha.hexdigest()


def cache_key(dsc, args):
    # The .dsc binds the source archives. Also invalidate on toolchain/dependency changes.
    config = {
        "source": digest(dsc),
        "architecture": output("dpkg", "--print-architecture"),
        "packages": output("dpkg-query", "-W", "-f=${binary:Package} ${Version} ${db:Status-Status}\\n"),
        "jobs": args.jobs,
        "profiles": args.profile,
        "environment": {k: v for k, v in os.environ.items()
                        if k.startswith("DEB_") or k in {
                            "CC", "CXX", "CFLAGS", "CXXFLAGS", "CPPFLAGS", "LDFLAGS", "SOURCE_DATE_EPOCH",
                        }},
    }
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def fetch(work, args):
    name, _, version = args.source.partition("@")
    target = args.source.replace("@", "=")
    subprocess.run(["apt-get", "--download-only", "--only-source", "source", target],
                   cwd=work, check=True)
    descriptors = list(work.glob("*.dsc"))
    if len(descriptors) != 1:
        raise ValueError("Expected one source descriptor. Check your deb-src entries and version.")
    dsc = descriptors[0]
    subprocess.run(["dpkg-source", "--require-strong-checksums", "-x", dsc, "source"],
                   cwd=work, check=True)
    src = work / "source"
    actual = output("dpkg-parsechangelog", "--show-field", "Source", cwd=src)
    release = output("dpkg-parsechangelog", "--show-field", "Version", cwd=src)
    if actual != name or (version and version != release):
        raise ValueError(f"Unexpected source: {actual}@{release}")
    print(f"Source: {actual}@{release}", flush=True)
    return dsc


def artifacts(folder):
    files = sorted(folder.glob("*.deb"))
    if not files or any(f.is_symlink() or not f.is_file() for f in files):
        raise ValueError(f"Missing or invalid binary packages in {folder}")
    return {f.name: digest(f) for f in files}


def cached_artifacts(dest):
    if dest.is_symlink() or (dest / "SHA256.json").is_symlink():
        raise ValueError("Refusing a symlinked cache entry")
    hashes = artifacts(dest)
    if hashes != json.loads((dest / "SHA256.json").read_text(encoding="utf-8")):
        raise ValueError(f"Cached artifacts changed. Review {dest} or use a fresh --cache-dir.")
    print(f"Cache hit: {dest}")
    return hashes


def build(work, args):
    dsc = fetch(work, args)
    src = work / "source"
    profiles = ["-P" + ",".join(args.profile)] if args.profile else []
    try:
        subprocess.run(["dpkg-checkbuilddeps", *profiles], cwd=src, check=True)
    except subprocess.CalledProcessError:
        print("Check the missing dependencies above. Preview changes with:", file=sys.stderr)
        profile = ["--build-profiles=" + ",".join(args.profile)] if profiles else []
        print("apt-get --simulate build-dep --only-source", *profile, args.source.replace("@", "="), file=sys.stderr)
        raise

    dest = work.parent / cache_key(dsc, args)
    if dest.is_symlink() or dest.exists():
        hashes = cached_artifacts(dest)
    else:
        subprocess.run(["dpkg-buildpackage", "--build=binary", "--no-sign",
                        f"--jobs={args.jobs}", *profiles], cwd=src, check=True)
        hashes = artifacts(work)
        # Publish only a complete, successful build; the work directory is on the same filesystem.
        staging = work / "results"
        staging.mkdir(mode=0o700)
        for name in hashes:
            (work / name).rename(staging / name)
        (staging / "SHA256.json").write_text(json.dumps(hashes, indent=2) + "\n", encoding="utf-8")
        try:
            staging.rename(dest)
        except OSError as error:
            # Another builder may have published this key while we compiled.
            if error.errno not in (errno.ENOTEMPTY, errno.EEXIST) or not dest.exists():
                raise
            hashes = cached_artifacts(dest)
    return [dest / name for name in hashes]


def install(files, name, simulate):
    matches = [f for f in files if output("dpkg-deb", "--field", f, "Package") == name]
    if len(matches) != 1:
        raise ValueError(f"Expected one binary named {name}. Review the build outputs above.")
    # Expose sibling outputs for dependency resolution without requesting their installation.
    command = ["apt-get", "--no-remove"]
    for path in files:
        if path != matches[0]:
            command.extend(["--with-source", path])
    command.extend(["install", matches[0]])
    if simulate:
        command.insert(1, "--simulate")
    else:
        command = ["sudo", "--", *command]
    subprocess.run(command, check=True)


def main(argv=None):
    args = parse_args(argv)
    try:
        if os.geteuid() == 0:
            raise ValueError("Build as a regular user. Only --install invokes sudo.")
        cache = args.cache_dir.expanduser().resolve()
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            info = cache.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError("Choose your own cache directory without group or other write access.")
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            files = build(Path(tmp), args)
        for path in files:
            print(path, flush=True)
        if args.install:
            install(files, args.install, args.simulate)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Source build: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

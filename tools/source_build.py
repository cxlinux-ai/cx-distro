#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Build a trusted Debian source package as a normal user. See docs/source-build.md."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from email.parser import Parser
from pathlib import Path

SPEC = re.compile(r"([a-z0-9][a-z0-9+.-]+)(?:@([0-9][a-zA-Z0-9.+:~-]*))?")


@dataclass(frozen=True)
class Source:
    name: str
    version: str
    descriptor: str
    sha256: str


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def checksum(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve(spec):
    match = SPEC.fullmatch(spec)
    if not match:
        raise ValueError("expected a source name or source@version")
    name, pin = match.groups()
    records = output("apt-cache", "showsrc", "--only-source", name)
    best = None
    for paragraph in re.split(r"\n\s*\n", records):
        entry = Parser().parsestr(paragraph)
        version = entry.get("Version")
        if entry.get("Package") != name or not version or (pin and pin != version):
            continue
        if best and subprocess.run(
            ["dpkg", "--compare-versions", version, "gt", best.version]
        ).returncode:
            continue
        for line in entry.get("Checksums-Sha256", "").splitlines():
            fields = line.split()
            if len(fields) == 3 and fields[2].endswith(".dsc"):
                best = Source(name, version, fields[2], fields[0])
                break
    if not best:
        raise ValueError(f"No matching source for {spec}. Check deb-src and the version.")
    return best


def cache_key(source, jobs, profiles):
    # Debian artifact filenames omit epochs. The source index still records them.
    state = output("dpkg-query", "-W")
    build_env = {k: os.getenv(k) for k in (
        "DEB_BUILD_OPTIONS", "DEB_BUILD_PROFILES", "SOURCE_DATE_EPOCH",
        "CFLAGS", "CXXFLAGS", "CPPFLAGS", "LDFLAGS", "CC", "CXX",
    )}
    settings = [source.name, source.version, source.sha256, jobs, profiles,
                output("dpkg", "--print-architecture"), state, build_env]
    return hashlib.sha256(json.dumps(settings).encode()).hexdigest()


def build(source, jobs, profiles, work):
    subprocess.run(["apt-get", "source", "--only-source", "--download-only",
                    f"{source.name}={source.version}"], cwd=work, check=True)
    descriptor, = work.glob("*.dsc")
    if descriptor.name != source.descriptor or checksum(descriptor) != source.sha256:
        raise ValueError("Downloaded descriptor does not match the source index")
    tree = work / "src"
    subprocess.run(["dpkg-source", "-x", descriptor, tree], cwd=work, check=True)
    profile_args = ["-P" + profiles] if profiles else []
    subprocess.run(["dpkg-checkbuilddeps", *profile_args], cwd=tree, check=True)
    subprocess.run(["dpkg-buildpackage", "-b", "-uc", "-us", f"-j{jobs}", *profile_args],
                   cwd=tree, check=True)


def verified_files(entry):
    manifest = json.loads((entry / "files.json").read_text())
    if not isinstance(manifest, dict) or not manifest:
        raise ValueError(f"Empty build in {entry}")
    files = {}
    for filename, expected in manifest.items():
        artifact = entry / filename
        if (artifact.name != filename or artifact.suffix != ".deb" or artifact.is_symlink()
                or checksum(artifact) != expected):
            raise ValueError(f"Invalid build cache in {entry}")
        package = output("dpkg-deb", "-f", artifact, "Package")
        if package in files:
            raise ValueError(f"Multiple binaries for {package}")
        files[package] = artifact
    return files


def cached_build(source, jobs, profiles, cache):
    entry = cache / cache_key(source, jobs, profiles)
    if entry.exists():
        print(f"Cache hit: {entry}")
        return verified_files(entry)
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as work, tempfile.TemporaryDirectory(dir=cache) as tmp:
        build(source, jobs, profiles, Path(work))
        result = Path(tmp) / "result"
        result.mkdir()
        manifest = {}
        for deb in sorted(Path(work).glob("*.deb")):
            if deb.is_symlink() or not deb.is_file():
                raise ValueError("Expected regular package files")
            target = result / deb.name
            shutil.copyfile(deb, target)
            manifest[deb.name] = checksum(target)
        (result / "files.json").write_text(json.dumps(manifest))
        verified_files(result)
        try:
            result.rename(entry)  # Publish only a complete build.
        except OSError:
            if not entry.is_dir():
                raise
    return verified_files(entry)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="source or source@version")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--profiles", default="", help="comma-separated Debian build profiles")
    root = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache")
    parser.add_argument("--cache", default=root / "cx/source", type=Path)
    parser.add_argument("--install", action="append", metavar="BINARY", default=[])
    parser.add_argument("--apply", action="store_true", help="ask APT to install after simulation")
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        raise ValueError("Build as a normal user, not as root")
    if args.jobs < 1 or (args.profiles and not re.fullmatch(
        r"[a-z0-9][a-z0-9+.-]*(,[a-z0-9][a-z0-9+.-]*)*", args.profiles
    )):
        parser.error("invalid job count or build profiles")
    if args.apply and not args.install:
        parser.error("--apply requires --install BINARY")
    source = resolve(args.source)
    print(f"Source: {source.name} {source.version}", flush=True)
    files = cached_build(source, args.jobs, args.profiles, args.cache.resolve())
    for name, path in files.items():
        print(f"{name}: {path}")
    if args.install:
        missing = set(args.install) - files.keys()
        if missing:
            raise ValueError("Not built by this source: " + ", ".join(sorted(missing)))
        plan = ["--no-remove", "install", *(files[n] for n in dict.fromkeys(args.install))]
        subprocess.run(["apt-get", "--simulate", *plan], check=True)
        if args.apply:
            subprocess.run(["sudo", "apt-get", *plan], check=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))

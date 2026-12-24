#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Check Debian archives and installed payloads against one signed APT index."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

MAX_INDEX = 256 * 1024 * 1024
MAX_RELEASE = 16 * 1024 * 1024


def read_limited(stream, limit):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("metadata exceeds size limit")
    return data


def signed_release(args, work):
    """Use gpgv's verified output for InRelease. Never parse a cleartext envelope."""
    if not args.keyring.is_file():
        raise ValueError("expected a repository-specific keyring file")
    raw = work / "release"
    with args.release.open("rb") as stream:
        raw.write_bytes(read_limited(stream, MAX_RELEASE))
    cmd = ["gpgv", "--homedir", str(work), "--keyring", str(args.keyring.resolve(strict=True)),
           "--weak-digest", "SHA1", "--status-fd", "1"]
    if args.signature:
        signed = raw
        cmd.extend(["--", str(args.signature.resolve(strict=True)), str(raw)])
    else:
        signed = work / "verified"
        cmd.extend(["--output", str(signed), "--", str(raw)])
    result = subprocess.run(cmd, capture_output=True, timeout=30)
    status = [line.split() for line in result.stdout.splitlines() if line.startswith(b"[GNUPG:] ")]
    signers = [row[2].decode("ascii") for row in status if row[1] == b"VALIDSIG"]
    warnings = {b"EXPKEYSIG", b"EXPSIG", b"REVKEYSIG", b"KEYEXPIRED", b"SIGEXPIRED"}
    if result.returncode or not signers or any(row[1] in warnings for row in status):
        raise ValueError("release signature not verified with the supplied keyring")
    with signed.open("rb") as stream:
        return read_limited(stream, MAX_RELEASE), signers


def paragraphs(data):
    """Read the Deb822 fields used by Release and Packages, preserving continuations."""
    record = {}
    field = None
    for line in io.StringIO(data.decode("utf-8")):
        line = line.rstrip("\r\n")
        if not line:
            if record:
                yield record
                record = {}
            field = None
        elif line[0] in " \t" and field:
            record[field].append(line.strip())
        else:
            name, sep, value = line.partition(":")
            field = name.lower()
            if not sep or not field or field[0].isspace() or field in record:
                raise ValueError(f"invalid or duplicate field: {name!r}")
            record[field] = [value.strip()]
    if record:
        yield record


def field(row, key):
    values = row.get(key, [])
    if len(values) != 1 or not values[0]:
        raise ValueError(f"expected a single {key} value")
    return values[0]


def release_date(row, key):
    value = parsedate_to_datetime(field(row, key))
    if value.tzinfo is None:
        raise ValueError(f"missing time zone in {key}")
    return value


def check_source(row, args):
    if not all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+_-]*", v) for v in [args.component, args.arch]):
        raise ValueError("invalid component or architecture")
    if field(row, "origin") != args.origin or field(row, "suite") != args.suite:
        raise ValueError("unexpected repository origin or suite")
    now = datetime.now(timezone.utc)
    date = release_date(row, "date")
    if date > now + timedelta(seconds=10):
        raise ValueError("release date is in the future")
    if "valid-until" in row and release_date(row, "valid-until") <= now:
        raise ValueError("release has expired")
    if args.max_age_days is not None:
        if args.max_age_days <= 0 or (now - date).total_seconds() > args.max_age_days * 86400:
            raise ValueError("release exceeds maximum age or invalid maximum age")


def verified_index(row, args):
    ext = args.index.suffix if args.index.suffix in {".gz", ".xz"} else ""
    name = f"{args.component}/binary-{args.arch}/Packages{ext}"
    entries = [line.split() for line in row.get("sha256", [])]
    matches = [parts for parts in entries if len(parts) == 3 and parts[-1] == name]
    if len(matches) != 1:
        raise ValueError(f"expected one signed SHA256 for {name}")
    expected, size, _ = matches[0]
    with args.index.open("rb") as stream:
        blob = read_limited(stream, MAX_INDEX)
    if str(len(blob)) != size or hashlib.sha256(blob).hexdigest() != expected.lower():
        raise ValueError(f"size or SHA256 mismatch for {name}")
    if ext:
        opener = gzip.open if ext == ".gz" else lzma.open
        with opener(io.BytesIO(blob)) as stream:
            blob = read_limited(stream, MAX_INDEX)
    return blob, name


def packages(data, arch):
    records = {}
    for row in paragraphs(data):
        key = tuple(field(row, k) for k in ("package", "version", "architecture"))
        if key[2] not in {arch, "all"}:
            continue
        size, digest = field(row, "size"), field(row, "sha256").lower()
        if key in records or not size.isdecimal() or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError(f"ambiguous or malformed package record: {key!r}")
        records[key] = (int(size), digest)
    if not records:
        raise ValueError("no packages for requested architecture")
    return records


def digest_of(stream):
    total = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        total.update(chunk)
    return total.hexdigest()


def installed(target):
    fmt = r"${db:Status-Status}\t${Package}\t${Version}\t${Architecture}\n"
    cmd = ["dpkg-query", "--show", "--showformat=" + fmt, "--"]
    if target:
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?", target):
            raise ValueError("expected a package name, optionally qualified with :architecture")
        cmd.append(target)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    rows = [tuple(line.split("\t")[1:]) for line in result.stdout.splitlines()
            if line.startswith("installed\t")]
    if result.returncode or not rows:
        raise ValueError("no installed package matched or dpkg-query failed")
    return rows


def compare_payload(stream, root):
    checked, differences = 0, []
    with tarfile.open(fileobj=stream, mode="r|") as tar:
        for member in tar:
            name = Path(member.name)
            if name.is_absolute() or ".." in name.parts:
                raise ValueError("unexpected archive member path")
            if member.isdir():
                continue
            path = root / name
            checked += 1
            try:
                if member.issym():
                    same = path.is_symlink() and os.readlink(path) == member.linkname
                elif member.isfile():
                    mode = path.lstat().st_mode
                    same = False
                    if stat.S_ISREG(mode):
                        with path.open("rb") as actual, tar.extractfile(member) as source:
                            same = digest_of(actual) == digest_of(source)
                else:
                    raise ValueError(f"unsupported payload entry: {name}")
            except FileNotFoundError:
                same = False
            if not same:
                differences.append(str(name))
    return {"files": checked, "differences": differences}


def check_installed(key, expected, cache, work):
    if not expected:
        return {"status": "unverified", "reason": "installed version absent from index"}
    pkg, version, arch = key
    filename = f"{pkg}_{version.replace(':', '%3a')}_{arch}.deb"
    if Path(filename).name != filename:
        raise ValueError("unexpected cache filename")
    source = cache / filename
    if source.is_symlink() or not source.is_file():
        return {"status": "unverified", "reason": "no cached archive"}
    # Process the very same bytes that were hashed, never reopening the cache file.
    if source.stat().st_size != expected[0]:
        return {"status": "mismatch", "reason": "archive size"}
    archive = work / "package.deb"
    with source.open("rb") as f, archive.open("wb") as out:
        shutil.copyfileobj(f, out)
    with archive.open("rb") as f:
        if (archive.stat().st_size, digest_of(f)) != expected:
            return {"status": "mismatch", "reason": "archive size or SHA256"}
    with subprocess.Popen(["dpkg-deb", "--fsys-tarfile", str(archive)], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        with proc.stdout:
            result = compare_payload(proc.stdout, Path("/"))
        if proc.wait(timeout=30):
            raise ValueError("dpkg-deb failed to read the verified archive")
    return {**result, "status": "mismatch" if result["differences"] else "verified"}


def check_archive(path, records):
    if not path.is_file():
        return {"archive": str(path), "status": "unverified", "reason": "missing or not a regular file"}
    with path.open("rb") as stream:
        identity = (os.fstat(stream.fileno()).st_size, digest_of(stream))
    matches = [key for key, value in records.items() if value == identity]
    if len(matches) != 1:
        return {"archive": str(path), "status": "unverified", "reason": "no unique size and SHA256 match"}
    return {"archive": str(path), "package": " ".join(matches[0]), "status": "verified"}


def verify(args, work):
    data, signers = signed_release(args, work)
    release, = paragraphs(data)
    check_source(release, args)
    blob, name = verified_index(release, args)
    records = packages(blob, args.arch)
    if args.deb:
        results = [check_archive(path, records) for path in args.deb]
    else:
        results = []
        for key in installed(args.package):
            try:
                item = check_installed(key, records.get(key), args.archives, work)
            except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as exc:
                item = {"status": "unverified", "reason": str(exc)}
            results.append({"package": " ".join(key), **item})
    return {"origin": args.origin, "suite": args.suite, "date": field(release, "date"),
            "valid_until": field(release, "valid-until") if "valid-until" in release else None,
            "signers": signers, "index": name, "results": results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keyring", type=Path, required=True, help="trusted repository binary keyring")
    parser.add_argument("--release", type=Path, required=True, help="InRelease, or Release with --signature")
    parser.add_argument("--signature", type=Path, help="detached Release.gpg")
    parser.add_argument("--index", type=Path, required=True, help="Packages, Packages.gz or Packages.xz")
    parser.add_argument("--origin", required=True)
    parser.add_argument("--suite", required=True)
    parser.add_argument("--arch", default="amd64")
    parser.add_argument("--component", default="main")
    parser.add_argument("--max-age-days", type=int)
    parser.add_argument("--archives", type=Path, default=Path("/var/cache/apt/archives"))
    parser.add_argument("--json", action="store_true")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="check all installed packages against this index")
    group.add_argument("--deb", type=Path, nargs="+", help="check archive(s) only")
    group.add_argument("package", nargs="?", help="installed package")
    args = parser.parse_args(argv)
    try:
        with tempfile.TemporaryDirectory() as folder:
            report = verify(args, Path(folder))
    except (OSError, EOFError, ValueError, lzma.LZMAError, subprocess.SubprocessError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}))
        else:
            print(f"verification failed: {exc}", file=sys.stderr)
        return 2
    results = report["results"]
    count = sum(row["status"] == "verified" for row in results)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(args.origin, args.suite, report["date"], report["index"], "SHA256 OK")
        print("Verified release signature:", *report["signers"])
        if report["valid_until"]:
            print("Valid until:", report["valid_until"])
        elif args.max_age_days is None:
            print("No signed expiry. Consider --max-age-days.")
        for row in results:
            print(" ".join(row[k] for k in ("status", "archive", "package", "reason") if k in row))
            for name in row.get("differences", []):
                print("  differs or missing:", name)
        print(f"{count}/{len(results)} verified")
    return int(count != len(results))


if __name__ == "__main__":
    sys.exit(main())

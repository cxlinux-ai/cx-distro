#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Capture and monitor explicit, local text configurations on Linux."""

from __future__ import annotations

import argparse
import difflib
import hashlib
import math
import os
import re
import sqlite3
import stat
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

MAX_BYTES = 1024 * 1024
DEFAULT_STORE = Path.home() / ".local/state/cx/drift"


class Snapshot(NamedTuple):
    body: bytes
    mode: int
    uid: int
    gid: int


def inspect_file(path: Path) -> Snapshot | None:
    """Preserve exact bytes, even for a final line without a newline."""
    if not path.is_absolute() or path.resolve() != path or path.is_symlink():
        raise ValueError(f"symlinks are not supported: {path}")
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"expected a regular file: {path}")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"expected a regular file with one link: {path}")
        data = stream.read(MAX_BYTES + 1)
        final = os.fstat(fd)
    if final.st_ctime_ns != info.st_ctime_ns or not os.path.samestat(final, path.stat()):
        raise ValueError(f"file changed while reading: {path}")
    if len(data) > MAX_BYTES or b"\0" in data:
        raise ValueError(f"expected text up to 1 MiB: {path}")
    data.decode("utf-8")
    return Snapshot(data, stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid)


def capture(db, store, files):
    db.executescript("""
        CREATE TABLE baseline (path TEXT PRIMARY KEY, body BLOB, mode INT, uid INT, gid INT);
        CREATE TABLE events (id INTEGER PRIMARY KEY, at TEXT, path TEXT, state TEXT, fingerprint TEXT);
        CREATE INDEX by_path ON events(path, id);
    """)
    for file in files:
        path = Path(os.path.abspath(file))
        if store == path or store in path.parents or not str(path).isprintable():
            raise ValueError(f"invalid target: {path!r}")
        saved = inspect_file(path)
        if saved is None:
            raise ValueError(f"missing file: {path}")
        if os.listxattr(path):
            raise ValueError(f"extended attributes are not supported: {path}")
        db.execute("INSERT INTO baseline VALUES (?,?,?,?,?)", (str(path), *saved))


def create_store(store, filename, files):
    """Publish a complete, closed database without overwriting an existing baseline."""
    with tempfile.TemporaryDirectory(dir=store) as folder:
        temp = Path(folder) / "snapshot"
        with closing(sqlite3.connect(temp)) as db, db:
            capture(db, store, files)
        temp.chmod(0o600)
        os.link(temp, filename)
    print(f"Captured {len(files)} file(s) in {filename.stem}")


def restore(path, saved, observed):
    """Only replace simple, user-owned files in a trusted directory."""
    if saved.uid != os.geteuid() or saved.mode & 0o7000:
        raise ValueError(f"cannot restore ownership or special mode: {path}")
    if observed is not None:
        if observed.uid != saved.uid or observed.gid != saved.gid or os.listxattr(path):
            raise ValueError(f"ownership or extended attributes need manual review: {path}")
    fd, name = tempfile.mkstemp(dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            # A parent directory's default ACL can be inherited even by mkstemp.
            # Reject it before writing data or widening the ACL mask via fchmod.
            if os.listxattr(fd):
                raise ValueError(f"staged file inherited extended attributes: {path}")
            stream.write(saved.body)
            stream.flush()
            os.fchown(stream.fileno(), -1, saved.gid)
            os.fchmod(stream.fileno(), saved.mode)
            os.fsync(stream.fileno())
        if inspect_file(path) != observed or (observed is not None and os.listxattr(path)):
            raise ValueError(f"file changed during restore: {path}")
        if observed is None:
            os.link(temp, path)
        else:
            os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    if inspect_file(path) != saved or os.listxattr(path):
        raise ValueError(f"restore verification failed: {path}")


def show_diff(path, saved, current):
    if current is not None and current.mode != saved.mode:
        print(f"mode {saved.mode:04o} -> {current.mode:04o}")
    if current is not None and current[2:] != saved[2:]:
        print(f"uid:gid {saved.uid}:{saved.gid} -> {current.uid}:{current.gid}")
    before = saved.body.decode().splitlines(keepends=True)
    after = current.body.decode().splitlines(keepends=True) if current else []
    for line in difflib.unified_diff(before, after, f"baseline:{path}", str(path)):
        print(line, end="" if line.endswith("\n") else "\n\\ No newline at end of file\n")


def record(db, path, state, snapshot):
    # Distinguish edits made while already drifting, without logging their contents.
    fingerprint = None
    if snapshot:
        fingerprint = hashlib.sha256(str(snapshot[1:]).encode() + snapshot.body).hexdigest()
    last = db.execute("SELECT state, fingerprint FROM events WHERE path=? ORDER BY id DESC LIMIT 1",
                      (str(path),)).fetchone()
    if last == (state, fingerprint):
        return False
    if state == "clean" and (not last or last[0] == "restored"):
        return False
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db:
        db.execute("INSERT INTO events(at, path, state, fingerprint) VALUES (?,?,?,?)",
                   (now, str(path), state, fingerprint))
    return True


def scan(db, args, initial):
    dirty = False
    for name, *fields in db.execute("SELECT * FROM baseline ORDER BY path"):
        path = Path(name)
        saved = Snapshot(*fields)
        current = inspect_file(path)
        state = "missing" if current is None else "clean" if current == saved else "changed"
        new = record(db, path, state, current)
        if new or (initial and state != "clean"):
            print(f"{state}: {path}", flush=True)
            if args.diff and state != "clean":
                show_diff(path, saved, current)
        if state == "clean":
            continue
        if args.restore:
            restore(path, saved, current)
            record(db, path, "restored", saved)
            print(f"restored: {path}", flush=True)
        else:
            dirty = True
    sys.stdout.flush()
    return int(dirty)


def history(db, summary):
    if summary:
        rows = db.execute("""SELECT substr(at,1,10), path, state, count(*) FROM events
                             GROUP BY 1,2,3 ORDER BY 1,2,3""")
    else:
        rows = db.execute("SELECT at, path, state FROM events ORDER BY id")
    for row in rows:
        print(*row, sep="\t")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE, help="Private state directory")
    parser.add_argument("action", choices=["capture", "check", "watch", "history"])
    parser.add_argument("name", help="Baseline name")
    parser.add_argument("files", nargs="*", type=Path, help="Paths to capture")
    parser.add_argument("--diff", action="store_true", help="Print unified diffs including file contents")
    parser.add_argument("--restore", action="store_true", help="Replace changed or missing files")
    parser.add_argument("--interval", type=float, help="Seconds between scans in watch mode (default 2)")
    parser.add_argument("--summary", action="store_true", help="Group history by UTC day, file and state")
    args = parser.parse_args(argv)
    if not sys.platform.startswith("linux"):
        parser.error("This tool requires Linux")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", args.name):
        parser.error("Choose a simple baseline name")
    if bool(args.files) != (args.action == "capture"):
        parser.error("Only capture accepts and requires file paths")
    if args.action not in ("check", "watch") and (args.diff or args.restore):
        parser.error("--diff and --restore are only valid for check or watch")
    if args.summary and args.action != "history":
        parser.error("--summary requires history")
    if args.interval is not None and args.action != "watch":
        parser.error("--interval requires watch")
    if args.interval is None:
        args.interval = 2
    if not math.isfinite(args.interval) or not 0.1 <= args.interval <= 86400:
        parser.error("Use a polling interval between 0.1 and 86400 seconds")

    try:
        store = Path(os.path.abspath(args.store))
        if args.action == "capture":
            store.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = store.stat()
        if (store.resolve() != store or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError("choose a private store directory owned by you (mode 0700)")
        filename = store / (args.name + ".sqlite3")
        if args.action == "capture":
            create_store(store, filename, args.files)
            return 0
        info = filename.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077
                or info.st_uid != os.geteuid()):
            raise ValueError("expected a private baseline file owned by you")
        with closing(sqlite3.connect(filename.as_uri() + "?mode=rw", uri=True)) as db:
            if args.action == "history":
                history(db, args.summary)
                return 0
            status = scan(db, args, initial=True)
            if args.action == "check":
                return status
            while True:
                time.sleep(args.interval)
                scan(db, args, initial=False)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
        print(f"config drift: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

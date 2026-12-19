#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Switch between versioned package profiles backed by CX collections."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from collection_manager import (
    CollectionError, CollectionStore, apt_package_arg, load_collection, packages_for_plan,
)


# Restrict profile installs to package names with optional architecture and version.
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?(?:@[0-9][a-zA-Z0-9.+:~-]*)?")


def validate(packages):
    for item in packages:
        if not PACKAGE.fullmatch(item) or item.partition("@")[0].endswith("-"):
            raise CollectionError(f"invalid profile package: {item!r}")


def snapshot(store, target):
    name, _, constraint = target.partition("@")
    plan = store.plan(name, constraint)
    packages = packages_for_plan(plan)
    validate(packages)
    root = plan[-1]
    return {"collection": root.name, "version": root.version_string, "packages": packages}


def active(store):
    path = store.root / ".active.yaml"
    if not path.exists():
        return None
    profile = load_collection(path)
    validate(profile.packages)
    return {"collection": profile.name, "version": profile.version_string,
            "packages": list(profile.packages)}


def describe(profile):
    return f"{profile['collection']}@{profile['version']}" if profile else "(none)"


def diff(before, after):
    old = set(before["packages"]) if before else set()
    new = set(after["packages"])
    print(f"{describe(before)} -> {describe(after)}")
    for mark, changes in [("-", old - new), ("+", new - old)]:
        for package in sorted(changes):
            print(mark, package)


def save(store, document, *, activate=False):
    """Validate before publishing. Readers see either the old or the new file."""
    store.root.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=store.root, delete=False) as stream:
        temp = Path(stream.name)
    try:
        temp.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        profile = load_collection(temp)
        packages_for_plan([profile])
        validate(profile.packages)
        if activate:
            temp.replace(store.root / ".active.yaml")
        else:
            target = store.root / profile.name / (profile.version_string + ".yaml")
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(temp, target)
            except FileExistsError as exc:
                raise CollectionError(f"profile version already exists: {describe(document)}") from exc
    finally:
        temp.unlink(missing_ok=True)


def main(argv=None, *, runner=subprocess.run):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=Path.home() / ".local/share/cx/profiles")
    commands = parser.add_subparsers(required=True, dest="command")
    create = commands.add_parser("create")
    create.add_argument("name")
    create.add_argument("packages", nargs="+")
    create.add_argument("--version", default="1.0.0")
    commands.add_parser("active")
    commands.add_parser("list")
    commands.add_parser("import").add_argument("file", type=Path)
    export = commands.add_parser("export")
    export.add_argument("profile")
    export.add_argument("file", type=Path)
    compare = commands.add_parser("diff")
    compare.add_argument("before")
    compare.add_argument("after")
    switch = commands.add_parser("switch")
    switch.add_argument("profile")
    switch.add_argument("--install", action="store_true", help="Run apt-get before activation")
    args = parser.parse_args(argv)
    store = CollectionStore(args.store)
    try:
        if args.command == "create":
            save(store, {"collection": args.name, "version": args.version, "packages": args.packages})
        elif args.command == "import":
            profile = load_collection(args.file)
            if profile.dependencies:
                raise CollectionError("import a flattened profile exported with the profile tool")
            save(store, {"collection": profile.name, "version": profile.version_string,
                         "packages": list(profile.packages)})
        elif args.command == "export":
            document = snapshot(store, args.profile)
            content = yaml.safe_dump(document, sort_keys=False)
            stream = args.file.open("x", encoding="utf-8")
            try:
                with stream:
                    stream.write(content)
            except OSError:
                args.file.unlink(missing_ok=True)
                raise
        elif args.command == "list":
            for latest in store.list():
                for item in store.versions(latest.name):
                    print(f"{item.name}@{item.version_string}")
        elif args.command == "active":
            profile = active(store)
            print(describe(profile))
            if profile:
                print(*profile["packages"])
        elif args.command == "diff":
            diff(snapshot(store, args.before), snapshot(store, args.after))
        elif args.command == "switch":
            document = snapshot(store, args.profile)
            diff(active(store), document)
            if args.install:
                # Let APT compare against actual installed versions. A previous
                # switch may have changed only the desired package set.
                command = ["apt-get", "--no-remove", "install"]
                command.extend(apt_package_arg(item) for item in document["packages"])
                runner(command, check=True)
            save(store, document, activate=True)
        return 0
    except (CollectionError, OSError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

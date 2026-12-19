#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Turn an exported package list into a reviewed CX collection, entirely offline."""

from __future__ import annotations

import argparse
import configparser
import re
import runpy
import sys
from pathlib import Path

import yaml

from collection_manager import NAME_RE, Version, CollectionError


OPTIMIZER = Path(__file__).resolve().parents[1] / "apt/scripts/optimize-dependency-tree.py"
SOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+.@_:/-]*")
TARGET = re.compile(r"[a-z0-9][a-z0-9+.-]*")


def read_inventory(source, lines):
    """Parse name-only exports or dpkg selections, preserving source identifiers."""
    names = set()
    for number, line in enumerate(lines, 1):
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            continue
        if source == "dpkg":
            if len(fields) != 2 or fields[1] not in {"install", "hold", "deinstall", "purge"}:
                raise ValueError(f"line {number}: expected a dpkg selection")
            if fields[1] in {"deinstall", "purge"}:
                continue
            if fields[1] == "hold":
                print(f"Review hold on {fields[0]} (target version is not pinned)", file=sys.stderr)
        elif len(fields) != 1:
            raise ValueError(f"line {number}: expected one {source} package name")
        if not SOURCE.fullmatch(fields[0]):
            raise ValueError(f"line {number}: invalid package name")
        names.add(fields[0])
    if not names:
        raise ValueError("No installed packages in inventory")
    return sorted(names)


def pairs(rules):
    result = {}
    for rule in rules:
        key, _, value = rule.partition("=")
        if not key or not value or key in result:
            raise ValueError(f"Expected a unique source=target mapping: {rule}")
        result[key] = value
    return result


def translate_packages(names, rules):
    """Allow explicit one-to-many translations, including versioned formula names."""
    mappings = pairs(rules)
    unknown = mappings.keys() - set(names)
    if unknown:
        raise ValueError(f"Mappings absent from inventory: {', '.join(sorted(unknown))}")
    targets = set()
    for name in names:
        mapped = mappings.get(name, name).split(",")
        if not all(TARGET.fullmatch(target) for target in mapped):
            raise ValueError(f"Map {name} to valid Debian package names with --map")
        if mapped != [name]:
            print(f"{name} -> {', '.join(mapped)}")
        targets.update(mapped)
    return sorted(targets)


def translate_settings(path, rules):
    """Copy only explicitly selected INI keys, without interpolation or defaults."""
    if not path and not rules:
        return {}
    if not path or not rules:
        raise ValueError("Supply --ini and --setting together")
    parser = configparser.ConfigParser(interpolation=None, default_section="")
    parser.optionxform = str
    try:
        with path.open(encoding="utf-8") as stream:
            parser.read_file(stream)
    except configparser.Error as error:
        # Parser errors can echo unrelated configuration values.
        raise ValueError("Invalid INI input") from error
    settings = {}
    for source, target in pairs(rules).items():
        section, _, key = source.rpartition(".")
        app, _, option = target.rpartition(".")
        if not section or not key or not app or not option:
            raise ValueError("Settings use section.key=app.option")
        if not parser.has_option(section, key):
            raise ValueError(f"Missing INI key: {source}")
        if option in settings.setdefault(app, {}):
            raise ValueError(f"Duplicate destination: {target}")
        settings[app][option] = parser.get(section, key)
    return settings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=["apt", "dpkg", "rpm", "yum", "dnf", "pacman", "brew"])
    parser.add_argument("inventory", type=Path)
    parser.add_argument("--index", type=Path, action="append", required=True,
                        help="Target Packages or Packages.gz file (repeatable)")
    parser.add_argument("--map", action="append", default=[], metavar="OLD=NEW[,NEW]")
    parser.add_argument("--ini", type=Path)
    parser.add_argument("--setting", action="append", default=[], metavar="SECTION.KEY=APP.OPTION")
    parser.add_argument("--name", default="migrated")
    parser.add_argument("--version", default="1.0.0")
    parser.add_argument("--output", type=Path, help="Write a new collection YAML after checks")
    args = parser.parse_args(argv)
    try:
        if not NAME_RE.fullmatch(args.name):
            raise ValueError("Invalid collection name")
        Version.parse(args.version)
        with args.inventory.open(encoding="utf-8") as stream:
            names = read_inventory(args.source, stream)
        targets = translate_packages(names, args.map)
        settings = translate_settings(args.ini, args.setting)

        # Reuse the optimizer's provider, version and conflict handling.
        optimizer = runpy.run_path(str(OPTIMIZER))
        packages, providers = optimizer["load_packages"](Path.cwd(), args.index)
        plan = optimizer["resolve_targets"](targets, packages, providers)
        print(f"Source packages: {len(names)}. Resolved with dependencies: {len(plan.selected)}")
        for missing in sorted(set(plan.missing)):
            print(f"Missing: {missing}", file=sys.stderr)
        for conflict in sorted(set(plan.conflicts)):
            print(f"Conflict: {conflict}", file=sys.stderr)
        if plan.missing or plan.conflicts:
            return 1

        # Only roots are explicit installs. Leave transitive dependencies to APT.
        roots = sorted(set(plan.roots.values()))
        if not all(TARGET.fullmatch(name) for name in roots):
            raise ValueError("Invalid provider name in index")
        print("Collection packages: " + " ".join(roots))
        print("Resolved set: " + " ".join(sorted(plan.selected)))
        if args.output:
            document = {
                "collection": args.name,
                "version": args.version,
                "packages": roots,
                "configurations": settings,
            }
            content = yaml.safe_dump(document, sort_keys=False, allow_unicode=True)
            stream = args.output.open("x", encoding="utf-8")
            try:
                with stream:
                    stream.write(content)
            except OSError:
                args.output.unlink(missing_ok=True)
                raise
            print(f"Wrote {args.output}")
        return 0
    except (OSError, ValueError, CollectionError, yaml.YAMLError) as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

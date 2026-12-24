#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Create, plan, check and install standalone stack templates using CX collections."""

from __future__ import annotations

import argparse
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml
from collection_manager import (
    NAME_RE,
    CollectionError,
    CollectionStore,
    install_collection,
    load_collection,
    packages_for_plan,
)

BUILTINS = Path(__file__).resolve().parents[1] / "collections/templates"
MIB = 1024 * 1024


@dataclass(frozen=True)
class Hardware:
    architecture: str
    ram_mib: int
    free_mib: int


def local_hardware():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemTotal:"):
            ram = int(line.split()[1]) // 1024
            return Hardware(platform.machine(), ram, shutil.disk_usage("/").free // MIB)
    raise CollectionError("Cannot determine total RAM from /proc/meminfo")


def validate_template(path):
    template = load_collection(path)
    if template.dependencies:
        raise CollectionError("Stack templates must be standalone collections")
    packages_for_plan([template])
    for item in template.packages:
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*(?:@[0-9][a-zA-Z0-9.+:~-]*)?", item):
            raise CollectionError(f"Invalid stack package: {item!r}")
        if item.partition("@")[0].endswith("-"):
            raise CollectionError(f"Unexpected removal request: {item!r}")
    rules = template.configurations.get("hardware", {})
    if not isinstance(rules, dict) or rules.keys() - {"min_ram_mib", "min_free_mib", "architectures"}:
        raise CollectionError("Invalid hardware fields")
    for field in ("min_ram_mib", "min_free_mib"):
        value = rules.get(field, 0)
        if type(value) is not int or value < 0:
            raise CollectionError(f"{field} must be a non-negative integer")
    arch = rules.get("architectures", [])
    if not isinstance(arch, list) or not all(isinstance(a, str) and a.strip() for a in arch):
        raise CollectionError("architectures must be a list of names")
    return template


def incompatibilities(template, machine):
    rules = template.configurations.get("hardware", {})
    arches = rules.get("architectures")
    if arches and machine.architecture not in arches:
        yield f"requires one of {', '.join(arches)} (found {machine.architecture})"
    for key, label, actual in [
        ("min_ram_mib", "RAM", machine.ram_mib),
        ("min_free_mib", "free disk", machine.free_mib),
    ]:
        minimum = rules.get(key, 0)
        if actual < minimum:
            yield f"{label} requires {minimum} MiB (found {actual} MiB)"


def main(argv=None, *, detect=local_hardware, runner=subprocess.run):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    plan = commands.add_parser("plan", help="Preview one or more built-in stacks without installing")
    plan.add_argument("request", help="Quoted installation goals in the order you want them")
    plan.add_argument("--reply", action="append", default=[], help="Answer the next question by name")
    plan.add_argument("--interactive", action="store_true", help="Prompt for any remaining choices")
    plan.add_argument("--model", help="Ask a local model for hints on unmatched goals")
    plan.add_argument("--port", type=int, default=11434, help="Loopback model port (default 11434)")
    create = commands.add_parser("create")
    create.add_argument("name")
    create.add_argument("packages", nargs="+")
    create.add_argument("--ram", type=int, default=0, help="Minimum RAM in MiB")
    create.add_argument("--disk", type=int, default=0, help="Minimum free disk in MiB")
    create.add_argument("--arch", action="append", default=[])
    create.add_argument("--output", type=Path, required=True)
    for action in ("check", "install"):
        commands.add_parser(action).add_argument("template", help="Built-in name or YAML file")
    args = parser.parse_args(argv)

    try:
        if args.command == "create":
            document = {
                "collection": args.name, "version": "1.0.0", "packages": args.packages,
                "configurations": {"hardware": {
                    "min_ram_mib": args.ram, "min_free_mib": args.disk, "architectures": args.arch,
                }},
            }
            with tempfile.TemporaryDirectory(dir=args.output.parent) as folder:
                source = Path(folder) / "template.yaml"
                source.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
                validate_template(source)
                args.output.hardlink_to(source)
            return 0

        machine = detect()
        if args.command == "plan":
            from stack_planner import preview

            if not 1 <= args.port <= 65535:
                raise CollectionError("Invalid local model port")
            catalog = {path.stem: validate_template(path) for path in sorted(BUILTINS.glob("*.yaml"))}
            return preview(args, catalog, machine, incompatibilities)
        if args.command == "list":
            for path in sorted(BUILTINS.glob("*.yaml")):
                template = validate_template(path)
                result = ", ".join(incompatibilities(template, machine)) or "compatible"
                print(f"{template.name} [{result}] {template.description}")
            return 0

        path = Path(args.template)
        if not path.suffix and NAME_RE.fullmatch(args.template):
            path = BUILTINS / (args.template + ".yaml")
        with tempfile.TemporaryDirectory() as folder:
            # Check and install the same bytes without touching the user's registry.
            source = Path(folder) / "input.yaml"
            shutil.copyfile(path, source)
            template = validate_template(source)
            print(template.name, *template.packages)
            problems = list(incompatibilities(template, machine))
            if problems:
                raise CollectionError("; ".join(problems))
            if args.command == "install":
                store = CollectionStore(Path(folder) / "store")
                store.import_file(source)
                install_collection(store, template.name, runner=runner)
            return 0
    except (OSError, CollectionError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

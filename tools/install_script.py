#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Generate a standalone APT replay script from completed transactions or a CX plan."""

from __future__ import annotations

import argparse
import gzip
import re
import shlex
import sys
from pathlib import Path
from textwrap import indent

from collection_manager import CollectionError, CollectionStore, apt_package_arg, packages_for_plan


NAME = r"[a-z0-9][a-z0-9.+-]+(?::[a-z0-9][a-z0-9-]*)?"
ENTRY = re.compile(rf"({NAME}) \(([^(),\s]+)(,\s*automatic)?\)(?:,\s*|$)")
PACKAGE = re.compile(rf"{NAME}(?:=[0-9][A-Za-z0-9.+:~_-]*)?")


def history_roots(text: str) -> list[str]:
    """Keep explicit installs, not command lines or incidental dependency versions."""
    roots: set[str] = set()
    for transaction in re.split(r"(?m)^Start-Date:", text)[1:]:
        if "\nEnd-Date:" not in transaction or "\nError:" in transaction:
            continue
        for line in transaction.splitlines():
            action, _, rest = line.partition(":")
            if action not in {"Install", "Remove", "Purge"}:
                continue
            rest = rest.strip()
            while rest:
                entry = ENTRY.match(rest)
                if not entry:
                    raise ValueError(f"invalid {action} entry: {rest[:80]}")
                package, _, automatic = entry.groups()
                if action in {"Remove", "Purge"}:
                    roots.discard(package)
                elif not automatic:
                    roots.add(package)
                rest = rest[entry.end():]
    return sorted(roots)


def read_history(path: Path) -> str:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            return stream.read()
    return path.read_text(encoding="utf-8")


# Only the requested roots are arguments. Listing the resolved dependencies here
# would turn them into manual installs and keep them after the roots are removed.
INSTALL = r"""set -euo pipefail
packages=({PACKAGES})
apply=false
test_only=false
offline=false
stage=false
cache=()
while (( $# )); do
    case "$1" in
        --test) test_only=true ;;
        --apply) apply=true ;;
        --offline|--stage)
            if (( $# < 2 )) || [[ ! -d "$2" ]] || $offline || $stage; then
                echo "Expected one existing archive directory" >&2
                exit 2
            fi
            archive_dir=$(cd -- "$2" && pwd -P)
            cache=(-o "Dir::Cache::archives=$archive_dir/")
            if [[ "$1" = --stage ]]; then stage=true; else offline=true; fi
            shift ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done
if $test_only && { $apply || $stage; }; then
    echo "Do not combine --test with --apply or --stage" >&2
    exit 2
fi
apt=(apt-get --no-remove --no-upgrade "${cache[@]}")
if $stage; then
    if $apply; then echo "Do not combine --stage with --apply" >&2; exit 2; fi
    "${apt[@]}" --download-only -y install "${packages[@]}"
    exit
fi
"${apt[@]}" --simulate install "${packages[@]}"
if $offline; then
    # APT simulation alone succeeds even when a dependency archive is missing.
    missing=$("${apt[@]}" -qq -y --print-uris --download-only install "${packages[@]}")
    if [[ -n "$missing" ]]; then
        echo "Offline cache incomplete. APT still needs:" >&2
        printf '%s\n' "$missing" >&2
        exit 1
    fi
    apt+=(--no-download)
fi
if $apply; then
    "${apt[@]}" -y install "${packages[@]}"
fi
"""


def render(packages: list[str], fmt: str, template: str = "{{install}}") -> str:
    if not packages:
        raise ValueError("no requested packages to install")
    for spec in packages:
        if not PACKAGE.fullmatch(spec) or spec.endswith(("+", "-")):
            raise ValueError(f"invalid package argument: {spec!r}")
    if template.count("{{install}}") != 1 or "{{install}}" not in template.splitlines():
        raise ValueError("expected {{install}} once on a line of its own")
    commands = INSTALL.replace("{PACKAGES}", shlex.join(packages))
    script = template.replace("{{install}}", commands.rstrip()).rstrip() + "\n"
    if fmt == "powershell":
        if any(line.startswith("'@") for line in script.splitlines()):
            raise ValueError("template ends a PowerShell here-string")
        return ("# Run with pwsh on the Debian host\n$program = @'\n" + script +
                "'@\n& bash -c $program cx-install @args\nexit $LASTEXITCODE\n")
    if fmt == "ansible":
        return (
            "- name: Preview or install CX packages\n"
            "  hosts: all\n"
            "  gather_facts: false\n"
            "  tasks:\n"
            "    - name: Resolve packages with APT\n"
            "      ansible.builtin.command:\n"
            "        argv:\n"
            "          - /bin/bash\n"
            "          - -c\n"
            "          - |\n" + indent(script, " " * 12) +
            "          - cx-install\n"
            "          - \"{{ '--apply' if (cx_apply | default(false) | bool) else '--test' }}\"\n"
            "      environment:\n"
            "        LC_ALL: C\n"
            "      register: cx_plan\n"
            "      changed_when: cx_apply | default(false) | bool and 'Inst ' in cx_plan.stdout\n"
        )
    return "#!/usr/bin/env bash\n" + script


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--history", type=Path, action="append",
                        help="APT log or .gz, repeat in order from oldest to newest")
    source.add_argument("--collection", help="name of an imported CX collection")
    parser.add_argument("--store", type=Path, default=Path.home() / ".local/share/cx/collections")
    parser.add_argument("--format", choices=("bash", "powershell", "ansible"), default="bash")
    parser.add_argument("--template", type=Path, help="trusted Bash template with one {{install}} line")
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.history:
            packages = history_roots("\n".join(read_history(path) for path in args.history))
        else:
            plan = CollectionStore(args.store).plan(args.collection)
            packages = [apt_package_arg(pkg) for pkg in packages_for_plan(plan)]
        template = args.template.read_text(encoding="utf-8") if args.template else "{{install}}"
        content = render(packages, args.format, template)
        with args.output.open("x", encoding="utf-8", newline="\n") as out:
            out.write(content)
    except (CollectionError, ValueError, OSError, EOFError) as exc:
        print(f"Cannot generate installation script: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

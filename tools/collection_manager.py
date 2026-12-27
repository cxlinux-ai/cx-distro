#!/usr/bin/env python3
"""Manage versioned CX package collections described as YAML."""

from __future__ import annotations

import argparse
import functools
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

import yaml


NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?$")


class CollectionError(ValueError):
    """Raised for invalid collections or resolution/install failures."""


@functools.total_ordering
@dataclass(frozen=True)
class Version:
    major: int
    minor: int
    patch: int
    prerelease: str = ""

    @classmethod
    def parse(cls, value: str) -> "Version":
        match = VERSION_RE.fullmatch(value)
        if not match:
            raise CollectionError(f"invalid semantic version: {value!r}")
        return cls(int(match[1]), int(match[2]), int(match[3]), match[4] or "")

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        core_self = (self.major, self.minor, self.patch)
        core_other = (other.major, other.minor, other.patch)
        if core_self != core_other:
            return core_self < core_other
        if self.prerelease == other.prerelease:
            return False
        if not self.prerelease:
            return False
        if not other.prerelease:
            return True

        left = self.prerelease.split(".")
        right = other.prerelease.split(".")
        for left_id, right_id in zip(left, right):
            if left_id == right_id:
                continue
            left_numeric = left_id.isdigit()
            right_numeric = right_id.isdigit()
            if left_numeric and right_numeric:
                return int(left_id) < int(right_id)
            if left_numeric != right_numeric:
                return left_numeric
            return left_id < right_id
        return len(left) < len(right)


@dataclass(frozen=True)
class Dependency:
    name: str
    constraint: str = ""

    @classmethod
    def parse(cls, raw: str) -> "Dependency":
        if not isinstance(raw, str) or not raw.strip():
            raise CollectionError("collection dependencies must be non-empty strings")
        text = raw.strip()
        if "@" not in text:
            name, constraint = text, ""
        else:
            name, constraint = text.split("@", 1)
        if not NAME_RE.fullmatch(name):
            raise CollectionError(f"invalid collection dependency name: {name!r}")
        return cls(name, constraint.strip())


@dataclass(frozen=True)
class Collection:
    name: str
    version: Version
    description: str
    packages: tuple[str, ...]
    dependencies: tuple[Dependency, ...]
    configurations: dict[str, Any]
    source: Path

    @property
    def version_string(self) -> str:
        value = f"{self.version.major}.{self.version.minor}.{self.version.patch}"
        return f"{value}-{self.version.prerelease}" if self.version.prerelease else value


def _version_satisfies(version: Version, constraint: str) -> bool:
    if not constraint:
        return True
    for token in (piece.strip() for piece in constraint.split(",")):
        if not token:
            continue
        match = re.fullmatch(r"(>=|<=|==|=|>|<)?\s*(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)", token)
        if not match:
            raise CollectionError(f"unsupported version constraint: {constraint!r}")
        op = match[1] or "=="
        wanted = Version.parse(match[2])
        if op in ("=", "==") and version != wanted:
            return False
        if op == ">=" and version < wanted:
            return False
        if op == "<=" and version > wanted:
            return False
        if op == ">" and version <= wanted:
            return False
        if op == "<" and version >= wanted:
            return False
    return True


def _parse_package(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise CollectionError("packages must be non-empty strings")
    package = raw.strip()
    if any(ch.isspace() for ch in package):
        raise CollectionError(f"package entries may not contain whitespace: {package!r}")
    if package.startswith("-") or any(ch in package for ch in ";|&`$\n\r"):
        raise CollectionError(f"unsafe package entry: {package!r}")
    if package.count("@") > 1:
        raise CollectionError(f"invalid versioned package: {package!r}")
    if "@" in package:
        name, version = package.split("@", 1)
        if not name or not version:
            raise CollectionError(f"invalid versioned package: {package!r}")
    return package


def load_collection(path: Path) -> Collection:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise CollectionError(f"cannot read collection {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise CollectionError("collection document must be a YAML mapping")

    allowed = {"collection", "version", "description", "packages", "dependencies", "configurations"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise CollectionError(f"unknown collection fields: {', '.join(unknown)}")

    name = raw.get("collection")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise CollectionError("collection must be a simple non-empty name")
    version_raw = raw.get("version")
    if not isinstance(version_raw, str):
        raise CollectionError("version must be a quoted semantic version string")
    version = Version.parse(version_raw)

    description = raw.get("description", "")
    if not isinstance(description, str):
        raise CollectionError("description must be a string")

    raw_packages = raw.get("packages")
    if not isinstance(raw_packages, list) or not raw_packages:
        raise CollectionError("packages must be a non-empty list")
    packages = tuple(_parse_package(item) for item in raw_packages)
    if len(set(packages)) != len(packages):
        raise CollectionError("packages must not contain duplicates")

    raw_dependencies = raw.get("dependencies", [])
    if not isinstance(raw_dependencies, list):
        raise CollectionError("dependencies must be a list")
    dependencies = tuple(Dependency.parse(item) for item in raw_dependencies)
    dep_names = [dep.name for dep in dependencies]
    if len(set(dep_names)) != len(dep_names):
        raise CollectionError("collection dependencies must not contain duplicates")
    if name in dep_names:
        raise CollectionError("a collection cannot depend on itself")

    configurations = raw.get("configurations", {})
    if configurations is None:
        configurations = {}
    if not isinstance(configurations, dict):
        raise CollectionError("configurations must be a mapping")

    return Collection(name, version, description, packages, dependencies, configurations, path)


class CollectionStore:
    """Filesystem registry storing one YAML file per collection version."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, name: str, version: Version) -> Path:
        return self.root / name / f"{version.major}.{version.minor}.{version.patch}{('-' + version.prerelease) if version.prerelease else ''}.yaml"

    def import_file(self, source: Path, *, replace: bool = False) -> Collection:
        collection = load_collection(source)
        target = self._path(collection.name, collection.version)
        if target.exists() and not replace:
            raise CollectionError(f"collection already imported: {collection.name}@{collection.version_string}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        return load_collection(target)

    def versions(self, name: str) -> list[Collection]:
        directory = self.root / name
        if not directory.is_dir():
            return []
        result: list[Collection] = []
        for path in directory.glob("*.yaml"):
            result.append(load_collection(path))
        return sorted(result, key=lambda item: item.version, reverse=True)

    def resolve(self, name: str, constraint: str = "") -> Collection:
        if not NAME_RE.fullmatch(name):
            raise CollectionError(f"invalid collection name: {name!r}")
        for collection in self.versions(name):
            if _version_satisfies(collection.version, constraint):
                return collection
        suffix = f" matching {constraint}" if constraint else ""
        raise CollectionError(f"collection not found: {name}{suffix}")

    def list(self) -> list[Collection]:
        if not self.root.is_dir():
            return []
        latest: list[Collection] = []
        for child in sorted(self.root.iterdir()):
            if child.is_dir():
                versions = self.versions(child.name)
                if versions:
                    latest.append(versions[0])
        return latest

    def export(self, name: str, destination: Path, constraint: str = "") -> Collection:
        collection = self.resolve(name, constraint)
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(collection.source, destination)
        return collection

    def plan(self, name: str, constraint: str = "") -> list[Collection]:
        ordered: list[Collection] = []
        visited: set[tuple[str, Version]] = set()
        stack: list[str] = []

        def visit(dep_name: str, dep_constraint: str) -> None:
            if dep_name in stack:
                cycle = " -> ".join([*stack, dep_name])
                raise CollectionError(f"collection dependency cycle: {cycle}")
            collection = self.resolve(dep_name, dep_constraint)
            key = (collection.name, collection.version)
            if key in visited:
                return
            stack.append(dep_name)
            for dependency in collection.dependencies:
                visit(dependency.name, dependency.constraint)
            stack.pop()
            visited.add(key)
            ordered.append(collection)

        visit(name, constraint)
        return ordered


def packages_for_plan(plan: Iterable[Collection]) -> list[str]:
    seen: dict[str, str | None] = {}
    result: list[str] = []
    for collection in plan:
        for package in collection.packages:
            if "@" in package:
                package_name, requested_version = package.split("@", 1)
            else:
                package_name, requested_version = package, None

            if package_name in seen:
                if seen[package_name] != requested_version:
                    previous = f"{package_name}@{seen[package_name]}" if seen[package_name] else package_name
                    raise CollectionError(
                        f"conflicting package requirements: {previous!r} and {package!r}"
                    )
                continue

            seen[package_name] = requested_version
            result.append(package)
    return result


def apt_package_arg(package: str) -> str:
    """Translate collection name@version notation to apt's name=version form."""
    if "@" not in package:
        return package
    name, version = package.rsplit("@", 1)
    if not name or not version:
        raise CollectionError(f"invalid versioned package: {package!r}")
    return f"{name}={version}"


# Keep the stock installer unchanged. Recovery accepts concrete Debian names
# and optional exact pins only: no patterns, local files or removal requests.
APT_TARGET = re.compile(
    r"[a-z0-9][a-z0-9+.-]*(?<!-)(?::[a-z0-9][a-z0-9-]*(?<!-))?(?:=[0-9][a-zA-Z0-9.:+~-]*)?"
)
NO_CACHE = ["-o", "Acquire::http::No-Cache=true", "-o", "Acquire::https::No-Cache=true"]


def _recovery_arg(target: str) -> str:
    # APT 2.6 can strip a trailing + and silently install 1.0 for a 1.0+
    # pin. Match the literal character, or qualify a name like g++.
    if not APT_TARGET.fullmatch(target) or target.endswith("-"):
        raise CollectionError("recovery requires plain Debian package names and optional exact versions")
    if target.endswith("+"):
        return target[:-1] + "[+]" if "=" in target else target + ":native"
    return target


def _apt_remedy(output: str, *, refreshed: bool) -> str | None:
    """Classify C-locale acquisition diagnostics. Unrecognized errors stop."""
    errors = [s[3:] for s in output.splitlines() if s.startswith("E: ")]
    actions = set()
    for message in errors:
        if message.startswith("Failed to fetch "):
            # Ignore the URI, which can contain credentials or misleading words.
            parts = message[len("Failed to fetch ") :].split(maxsplit=1)
            cause = parts[1] if len(parts) == 2 else ""
            if re.match(r"(401|403)\b", cause):
                return "denied"
            if re.match(r"(404|410)\b", cause):
                actions.add("refresh")
            elif re.match(
                r"(408|500|502|503|504)\b|Hash Sum mismatch|File has unexpected size|"
                r"Temporary failure resolving|Could not connect to|Connection (failed|reset|timed out)",
                cause,
            ):
                actions.add("retry")
            else:
                return None
        elif message.startswith(("Packages were downgraded and -y", "Held packages were changed and -y")):
            return "confirm"
        elif message.startswith(("Unable to fetch some archives", "Some files failed to download")):
            continue
        elif (
            message.startswith("Unable to locate package ")
            or message.endswith("has no installation candidate")
            or (message.startswith("Version '") and message.endswith("was not found"))
        ):
            actions.add("refresh")
        elif message.startswith("Unable to correct problems") and re.search(
            r"\b(?:Pre-?)?Depends: [^\n]+ but (?:it is not (?:installable|going to be installed)|"
            r"\S+ is to be installed)\b",
            output,
        ):
            actions.add("refresh")
        elif message.startswith(
            ("The following information from --solver", "Couldn't find any package by glob ")
        ):
            continue
        else:
            return None
    # Refresh first on mixed errors. A repeated 404 must not mask the
    # still-unused clean retry for another archive.
    if "refresh" in actions and not refreshed:
        return "refresh"
    if "retry" in actions:
        return "retry"
    return "refresh" if "refresh" in actions else None


def _recent_retry(hint: Path, key: bytes) -> bool:
    """One advisory cache hint. Never read commands, sources or packages from it."""
    try:
        if not hint.is_file() or not 0 <= time.time() - hint.stat().st_mtime < 3600:
            return False
        with hint.open("rb") as file:
            return file.read(len(key) + 1) == key
    except OSError:
        return False


def _remember_retry(hint: Path, key: bytes) -> None:
    try:
        hint.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=hint.parent) as folder:
            pending = Path(folder) / "hint"
            pending.touch(mode=0o600)
            pending.write_bytes(key)
            pending.replace(hint)
    except OSError:
        pass  # A successful install must not fail because the cache is read-only.


def _recover_install(targets: list[str], assume_yes: bool, runner: Callable[..., Any]) -> None:
    """Recover before dpkg, using only the machine's configured APT sources."""
    selectors = [_recovery_arg(t) for t in targets]
    if not selectors:
        raise CollectionError("no packages to recover")
    hint = Path.home() / ".cache" / "cx" / "apt-retry"
    key = hashlib.sha256("\n".join(sorted(targets)).encode()).digest()
    uncached = _recent_retry(hint, key)
    retried = refreshed = False

    def prepare(command: list[str]) -> subprocess.CompletedProcess:
        return runner(
            command,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "LC_ALL": "C"},
            text=True,
            errors="replace",
        )

    with tempfile.TemporaryDirectory(prefix="cx-apt-") as folder:
        root = Path(folder)
        # Let APT's _apt user traverse to its partial directories.
        root.chmod(0o711)
        # Even a download-only no-op can fire the install success hook. Leave
        # preconditions intact and reserve that notification for the real call.
        stage = root / "stage.conf"
        stage.write_text("#clear APT::Install::Post-Invoke-Success;\n", encoding="ascii")
        options = [
            "-o",
            "Dir::Cache::pkgcache=",
            "-o",
            "Dir::Cache::srcpkgcache=",
            "-o",
            "Acquire::Retries=0",
            "-o",
            "APT::Get::Fix-Missing=false",
            # Otherwise a missing name such as x.y can silently select x-y.
            "-o",
            "APT::Cmd::Pattern-Only=true",
        ]
        download = ["--download-only", "--yes", "-q=1", "-c", str(stage)]
        if not assume_yes:
            # Allow staging so interactive users can review the real prompt.
            # Neither flag is forwarded to apply or to unattended installs.
            download.extend(["--allow-downgrades", "--allow-change-held-packages"])
        if uncached:
            print("APT: requesting fresh transfers based on the last successful retry.", file=sys.stderr)
        # One clean transfer and one index refresh, in either order.
        while True:
            attempt = int(retried) + int(refreshed)
            archives = root / f"archives-{attempt}"
            archives.mkdir()
            archives.chmod(0o711)
            common = [
                "apt-get",
                *options,
                "-o",
                f"Dir::Cache::archives={archives}",
                "--no-remove",
                "install",
            ]
            print(f"APT: preparing archives (attempt {attempt + 1}/3).", file=sys.stderr)
            headers = NO_CACHE if uncached else []
            result = prepare([*common, *download, *headers, "--", *selectors])
            if result.returncode == 0:
                # The file method may report success without caching a .deb.
                if re.search(r"^Get:\d+ (file|cdrom):", result.stdout, re.MULTILINE):
                    raise CollectionError("Local media cannot be staged. Run install without --recover.")
                break
            # Drop partial files before making room for the next complete set.
            shutil.rmtree(archives)
            remedy = _apt_remedy(result.stdout, refreshed=refreshed) if result.returncode == 100 else None
            if remedy == "retry" and not retried:
                print("APT: download or checksum error. Requesting a fresh copy.", file=sys.stderr)
                uncached = retried = True
            elif remedy == "refresh" and not refreshed:
                print("APT: missing archive or dependency. Refreshing private indexes.", file=sys.stderr)
                lists = root / "lists"
                lists.mkdir()
                lists.chmod(0o711)
                options.extend(["-o", f"Dir::State::lists={lists}"])
                update = prepare(["apt-get", *options, *NO_CACHE, "--error-on=any", "update"])
                if update.returncode:
                    raise CollectionError(
                        "APT index refresh failed. Check configured sources and signatures."
                    )
                refreshed = True
            else:
                reason = {
                    "denied": "repository access denied. Check credentials and permissions",
                    "confirm": "run without --yes to review a downgrade or held package change",
                    "retry": "download still failing after a clean retry",
                    "refresh": "package or dependency still unavailable after refreshing indexes",
                }.get(remedy, "check package pins, sources, locks and connectivity")
                raise CollectionError(f"APT preparation failed: {reason}. Installation has not started.")

        # Never retry this call: dpkg or a maintainer script may have changed
        # state before failing. Keep the caller's interactive confirmation.
        try:
            runner([*common, "--no-download", *(["-y"] if assume_yes else []), "--", *selectors], check=True)
        except subprocess.CalledProcessError as exc:
            raise CollectionError("APT install failed. Check dpkg --audit before retrying.") from exc
        if retried and not refreshed:
            _remember_retry(hint, key)


def install_collection(
    store: CollectionStore,
    name: str,
    constraint: str = "",
    *,
    assume_yes: bool = False,
    recover: bool = False,
    runner: Callable[..., Any] = subprocess.run,
) -> list[str]:
    plan = store.plan(name, constraint)
    packages = packages_for_plan(plan)
    targets = [apt_package_arg(package) for package in packages]
    try:
        if recover:
            _recover_install(targets, assume_yes, runner)
        else:
            runner(["apt-get", "install", *(["-y"] if assume_yes else []), *targets], check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CollectionError(f"package installation failed: {exc}") from exc
    return packages


def _target(text: str) -> tuple[str, str]:
    if "@" not in text:
        return text, ""
    name, constraint = text.split("@", 1)
    return name, constraint


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage versioned CX package collections")
    parser.add_argument("--store", type=Path, default=Path.home() / ".local/share/cx/collections")
    sub = parser.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate", help="validate a collection YAML file")
    validate.add_argument("file", type=Path)

    imp = sub.add_parser("import", help="import a collection into the local registry")
    imp.add_argument("file", type=Path)
    imp.add_argument("--replace", action="store_true")

    exp = sub.add_parser("export", help="export a collection YAML file for sharing")
    exp.add_argument("target", help="NAME or NAME@VERSION/CONSTRAINT")
    exp.add_argument("output", type=Path)

    sub.add_parser("list", help="list the latest version of imported collections")

    show = sub.add_parser("show", help="show a resolved collection")
    show.add_argument("target")

    plan = sub.add_parser("plan", help="resolve collection dependencies and package order")
    plan.add_argument("target")

    install = sub.add_parser("install", help="validate, resolve and install a collection")
    install.add_argument("target")
    install.add_argument("-y", "--yes", action="store_true", help="pass -y to apt-get")
    install.add_argument(
        "--recover", action="store_true",
        help="stage downloads, retry failed transfers and refresh missing package indexes before installing",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    store = CollectionStore(args.store)
    try:
        if args.command == "validate":
            collection = load_collection(args.file)
            print(f"valid: {collection.name}@{collection.version_string}")
        elif args.command == "import":
            collection = store.import_file(args.file, replace=args.replace)
            print(f"imported: {collection.name}@{collection.version_string}")
        elif args.command == "export":
            name, constraint = _target(args.target)
            collection = store.export(name, args.output, constraint)
            print(f"exported: {collection.name}@{collection.version_string} -> {args.output}")
        elif args.command == "list":
            for collection in store.list():
                print(f"{collection.name}@{collection.version_string}\t{collection.description}")
        elif args.command == "show":
            name, constraint = _target(args.target)
            collection = store.resolve(name, constraint)
            print(collection.source.read_text(encoding="utf-8"), end="")
        elif args.command == "plan":
            name, constraint = _target(args.target)
            plan = store.plan(name, constraint)
            for collection in plan:
                print(f"{collection.name}@{collection.version_string}")
            print("packages: " + " ".join(packages_for_plan(plan)))
        elif args.command == "install":
            name, constraint = _target(args.target)
            packages = install_collection(store, name, constraint, assume_yes=args.yes, recover=args.recover)
            print(f"installed {len(packages)} packages from {name}")
        return 0
    except CollectionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

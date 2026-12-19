"""Manage one CX-owned APT preferences fragment. Never run an installation."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

HEADER = "# Managed by CX package_pins.py. Use export to edit as JSON.\n"
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]+")
VERSION = re.compile(r"(?:[0-9]+:)?[0-9][A-Za-z0-9.+~\-]*(?:\.\*)?")


def validate(pins):
    if not isinstance(pins, dict):
        raise ValueError("expected a JSON object of package names and version strings")
    for name, version in pins.items():
        if not PACKAGE.fullmatch(name):
            raise ValueError(f"invalid binary package name: {name!r}")
        if (not isinstance(version, str) or not VERSION.fullmatch(version)
                or version.removesuffix(".*").endswith("-")):
            raise ValueError(f"invalid version for {name}: {version!r}")
    return pins


def unique(pairs):
    pins = dict(pairs)
    if len(pins) != len(pairs):
        raise ValueError("duplicate package in import")
    return pins


def render(pins):
    # APT uses the first matching specific record. Reject every other version,
    # even when the requested version has disappeared from the repository.
    return HEADER + "".join(
        f"\nPackage: {name}\nPin: version {version}\nPin-Priority: 999\n"
        f"\nPackage: {name}\nPin: version *\nPin-Priority: -1\n"
        for name, version in sorted(validate(pins).items())
    )


def read_pins(path):
    if path.is_symlink():
        raise ValueError("refusing a symlink as the pin file")
    try:
        raw = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return {}
    pins = dict(re.findall(r"^Package: (.+)\nPin: version (.+)\nPin-Priority: 999$", raw, re.M))
    if raw != render(pins):
        raise ValueError("not an intact CX pin file; refusing to overwrite")
    return pins


def save(path, text):
    # Write beside the target and replace only once the complete file is ready.
    tmp = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                             prefix=".cx-pins-", delete=False)
    try:
        with tmp:
            tmp.write(text)
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o644)
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def modify(args, pins):
    if args.command == "remove":
        if args.package not in pins:
            raise ValueError(f"{args.package} is not pinned")
        del pins[args.package]
    else:
        if args.command == "import":
            incoming = validate(json.loads(args.manifest.read_text(encoding="utf-8"),
                                           object_pairs_hook=unique))
            if not incoming:
                raise ValueError("empty import")
        else:
            name, _, version = args.spec.partition("@")
            incoming = validate({name: version})
        for name, version in incoming.items():
            if name in pins and pins[name] != version and not args.force:
                raise ValueError(f"{name} already pinned to {pins[name]}; use --force to replace")
        pins.update(incoming)
    return render(pins)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, default=Path("cx-pins.pref"))
    cmd = parser.add_subparsers(dest="command", required=True)
    for name in ("list", "export", "check", "add", "import", "remove"):
        sub = cmd.add_parser(name)
        if name in ("add", "import"):
            sub.add_argument("--force", action="store_true", help="replace conflicting pins")
        if name in ("add", "import", "remove"):
            sub.add_argument("--dry-run", action="store_true", help="print proposed APT file only")
        if name == "add":
            sub.add_argument("spec", metavar="PACKAGE@VERSION")
        elif name == "import":
            sub.add_argument("manifest", type=Path)
        elif name == "remove":
            sub.add_argument("package")
    args = parser.parse_args(argv)
    path = args.file
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.pref", path.name):
            raise ValueError("use a simple APT fragment filename such as cx-pins.pref")
        # Lock the directory, not the inode that is replaced by the atomic save.
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            writing = args.command in ("add", "import", "remove")
            fcntl.flock(directory, fcntl.LOCK_EX if writing else fcntl.LOCK_SH)
            pins = read_pins(path)
            if writing:
                text = modify(args, pins)
                if args.dry_run:
                    print(text, end="")
                else:
                    save(path, text)
                    print(f"Wrote {len(pins)} pin(s) to {path}")
            elif args.command == "export":
                print(json.dumps(pins, indent=2, sort_keys=True))
            elif args.command == "check":
                if not path.exists():
                    raise ValueError("pin file does not exist")
                print(f"Valid CX fragment: {len(pins)} pin(s)")
            else:
                for name, version in sorted(pins.items()):
                    print(f"{name}@{version}")
            if pins and (writing or args.command == "check"):
                print("Warning: pins can block security updates. Check apt-cache policy before use.",
                      file=sys.stderr)
        finally:
            os.close(directory)
    except (ValueError, OSError) as exc:
        print(f"package-pins: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

# SPDX-License-Identifier: BUSL-1.1
"""Explicit, per-user error reporting for the distro's ecosystem installer."""

import argparse
import contextlib
import fcntl
import http.client
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import ecosystem_install

MESSAGES = {
    "parse": "Invalid package specification",
    "manager": "Package manager not found",
    "preflight": "Package manager unavailable",
    "install": "Installation failed",
}
NOTICE = (
    "Share error categories, installer frames, software versions and CPU family. "
    "The receiver can see your network address. Local log of attempted reports: "
)


def setting():
    return Path.home() / ".config" / "cx" / "diagnostics"


def history():
    return Path.home() / ".local" / "state" / "cx" / "diagnostics.jsonl"


def receiver():
    url = os.environ.get("CX_TELEMETRY_URL", "")
    # No credentials, query strings, fragments or terminal control characters.
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?(?:/[\w./-]*)?", url, re.ASCII):
        return None
    try:
        if urlsplit(url).port != 0:
            return url
    except ValueError:
        pass
    return None


def consent():
    try:
        return setting().read_text(encoding="ascii")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        return "off"


def save(value):
    path = setting()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        tmp = Path(folder) / "choice"
        tmp.write_text(value, encoding="ascii")
        tmp.chmod(0o600)
        tmp.replace(path)


def configure(action, url):
    if action == "status":
        enabled = url and consent() == url
        print("Telemetry enabled for " + url if enabled else "Telemetry disabled")
        print(NOTICE + str(history()))
        return 0
    if action == "on":
        if not url:
            print("Set CX_TELEMETRY_URL to a trusted HTTPS receiver first.", file=sys.stderr)
            return 2
        print(NOTICE + str(history()))
    try:
        save(url if action == "on" else "off")
    except OSError:
        print("Could not save telemetry choice. Check your settings.", file=sys.stderr)
        return 1
    print("Telemetry enabled for " + url if action == "on" else "Telemetry disabled")
    return 0


def first_run(url):
    if not url or not sys.stdin.isatty() or not sys.stderr.isatty() or consent() is not None:
        return
    print(NOTICE + str(history()), file=sys.stderr)
    print(f"Send optional reports to {url}? [y/N] ", end="", file=sys.stderr, flush=True)
    try:
        accepted = input().strip().lower() in ("y", "yes")
        save(url if accepted else "off")
    except (EOFError, OSError):
        pass  # A missing or unreadable preference never grants permission.


def distro_version():
    changelog = Path(__file__).resolve().parents[1] / "packages/cx-core/debian/changelog"
    try:
        with changelog.open(encoding="utf-8") as entries:
            match = re.match(r"cx-core \(([0-9.]+-\d+)\)", entries.readline())
        return match.group(1) if match else "unknown"
    except (OSError, UnicodeError):
        return "unknown"


def event(stage, error):
    # Construct a new record. Never format errors, arguments, source lines or paths.
    trace = []
    tb = error.__traceback__
    while tb:
        for fn in (ecosystem_install.main, ecosystem_install.install_command):
            if tb.tb_frame.f_code is fn.__code__:
                trace.append(fn.__name__)
        tb = tb.tb_next
    kinds = (ValueError, FileNotFoundError, subprocess.CalledProcessError, OSError)
    kind = next((k.__name__ for k in kinds if isinstance(error, k)), "Other")
    kernel = re.match(r"\d{1,3}\.\d{1,3}", platform.release())
    arch = platform.machine()
    return {
        "stage": stage, "message": MESSAGES[stage], "error": kind, "stack": trace,
        "cx_core": distro_version(),
        "linux": kernel.group() if kernel else "unknown",
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "cpu": arch if arch in ("x86_64", "aarch64") else "other",
    }


def post(url, data):
    target = urlsplit(url)
    with contextlib.closing(http.client.HTTPSConnection(target.hostname, target.port, timeout=2)) as conn:
        conn.request("POST", target.path or "/", data, {"Content-Type": "application/json"})
        if not 200 <= conn.getresponse().status < 300:
            raise OSError("Report not accepted")


def report(stage, error):
    url = receiver()
    if not url or consent() != url:
        return
    try:
        data = json.dumps(event(stage, error), sort_keys=True).encode("ascii")
        path = history()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Record the exact request body before the one attempt. No offline queue.
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "ab") as log:
            os.fchmod(log.fileno(), 0o600)
            fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if consent() != url:
                return
            log.write(data + b"\n")
            log.flush()
        post(url, data)
    except (OSError, http.client.HTTPException, ValueError, RuntimeError):
        print("Could not submit an optional error report.", file=sys.stderr)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    url = receiver()
    if args[:1] == ["install"]:
        if args[1:] and not {"-h", "--help"}.intersection(args):
            first_run(url)
        return ecosystem_install.main(
            args[1:], runner=subprocess.run, which=shutil.which, report=report
        )
    parser = argparse.ArgumentParser(prog="cortex", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("install", help="Preview packages. See cortex install --help.")
    config = commands.add_parser("config")
    config.add_argument("key", choices=["telemetry"])
    config.add_argument("action", choices=["on", "off", "status"])
    return configure(parser.parse_args(args).action, url)

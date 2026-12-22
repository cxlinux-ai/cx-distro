#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Read-only package lessons. Commands are examples, never sent to a shell."""

import argparse
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


# The Debian package named docker is not the container engine.
LESSONS = {
    "docker.io": (
        "Docker runs applications in containers. A virtual machine (VM) uses virtual "
        "hardware and its own guest kernel. Linux containers on a Linux host share "
        "the host kernel. An image is the template from which a container starts.",
        "Check an image's source and pin its version. Access to the Docker "
        "socket can give control of the host. Avoid privileged containers.",
        "docker run --rm hello-world  # fetches a missing image, removes the container after it exits",
    ),
    "git": (
        "Git is distributed version control. Commits are snapshots. A branch "
        "points at a commit, and the staging area selects changes for the next one.",
        "Check git status and git diff --staged before committing. Keep credentials out of history.",
        "git init demo && git -C demo status",
    ),
    "nginx": (
        "NGINX serves files and can forward HTTP requests to application servers.",
        "Validate the configuration before reloading. Keep a copy of the working configuration.",
        "nginx -t  # check configuration before reloading",
    ),
}
STEPS = ("Concept", "Examples", "Practice")


def clean(text):
    return "".join(c for c in text if c.isprintable() or c == "\n").strip()


def lesson(package):
    if package in LESSONS:
        return LESSONS[package]
    # APT metadata is local. Do not refresh indexes or install anything.
    try:
        output = subprocess.run(
            ["apt-cache", "show", package], capture_output=True, text=True,
            timeout=5, check=True, errors="replace",
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in output.splitlines():
        if re.match(r"^Description(?:-[\w@.]+)?: ", line):
            return (clean(line.split(": ", 1)[1]),
                    "Review the candidate version, repository and proposed removals before installing.",
                    f"apt-cache show {package}  # read the package description")
    return None


def examples(package, sample):
    return (f"apt-cache policy {package}  # check which version APT would choose\n"
            f"apt-get -s install {package}  # simulate the install and inspect changes\n{sample}")


def inspect_versions(package):
    """Read stable fields from local policy output without retaining repository URLs."""
    try:
        output = subprocess.run(
            ["apt-cache", "policy", package], capture_output=True, text=True,
            timeout=5, check=True, errors="replace", env={**os.environ, "LC_ALL": "C"},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        output = ""
    fields = dict(re.findall(r"^ *(Installed|Candidate): +(\S+)", output, re.M))
    if not {"Installed", "Candidate"} <= fields.keys():
        return "No APT policy data available. Check your local package indexes."
    installed, candidate = clean(fields["Installed"]), clean(fields["Candidate"])
    if candidate == "(none)":
        hint = "No candidate. Check package sources before trying to install."
    elif installed == candidate:
        hint = "The installed version matches APT's candidate."
    elif installed == "(none)":
        hint = "Not installed. Preview the dependencies before installing."
    else:
        hint = "Versions differ. Simulate first and check for downgrades or removals."
    return f"{package} | Installed {installed} | Candidate {candidate}\n{hint}"


def model_reply(args, material, question, previous):
    instruction = (
        f"Teach a beginner about the Debian package {args.package}. "
        "Answer in at most three short sentences. Use the lesson as reference. "
        "Do not request credentials or suggest privileged actions.\n" + material
    )
    messages = [{"role": "system", "content": instruction}]
    if previous:
        messages += [{"role": "user", "content": previous[0]},
                     {"role": "assistant", "content": previous[1]}]
    messages.append({"role": "user", "content": question})
    body = json.dumps({"model": args.model, "messages": messages, "stream": False,
                       "temperature": 0, "max_tokens": 160})
    # The loopback server is opt-in. Ignore proxy settings and never follow redirects.
    client = http.client.HTTPConnection("127.0.0.1", args.port, timeout=30)
    try:
        client.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json"})
        reply = client.getresponse()
        raw = reply.read(65537)
        if reply.status == 200 and len(raw) <= 65536:
            answer = json.loads(raw)["choices"][0]["message"]["content"]
            if isinstance(answer, str):
                return clean(answer)
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, IndexError):
        pass
    finally:
        client.close()


def explain(args, info, question, previous=None):
    concept, practice, sample = info
    commands = examples(args.package, sample)
    # Keep known answers and commands deterministic even if a model is enabled.
    if args.package == "docker.io" and re.search(r"\b(vms?|virtual machines?|kernels?)\b", question, re.I):
        answer = concept
    elif re.search(r"\b(examples?|commands?|install|start|run)\b|--rm\b", question, re.I):
        answer = commands
    elif re.search(r"\b(safe|safety|risk|practices?|verify)\b", question, re.I):
        answer = practice
    elif args.package == "docker.io" and re.search(r"\bimages?\b", question, re.I):
        answer = ("An image packages a filesystem and configuration for starting a container. "
                  "A Linux container uses the Linux host's kernel at runtime.")
    else:
        answer = None
    if not answer and args.model:
        answer = model_reply(args, "\n".join([concept, practice, commands]), question, previous)
        if answer:
            print("Local model (verify before use):")
            print(answer)
            return answer
        print("Local model unavailable. Using lesson notes.", file=sys.stderr)
    if not answer:
        answer = concept + "\n" + practice
    print("Lesson notes:")
    print(answer)
    return answer


def load_progress(path):
    if path:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return {step for step in STEPS if step in data}
        except (OSError, ValueError):
            pass
    return set()


def save_progress(path, steps):
    if not path:
        return
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
            tmp = Path(out.name)
            out.write(json.dumps(sorted(steps)) + "\n")
        try:
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    except OSError:
        print("Progress not saved. This session can continue.", file=sys.stderr)


def session(args, info, path):
    done = load_progress(path)
    if args.reset:
        done.clear()
        save_progress(path, done)
    print(f"{args.package} | Examples only. Nothing is installed.")
    while True:
        print(f"{len(done)}/3 complete | 1 Concept  2 Examples  3 Practice  "
              "4 Ask  5 Local versions  q Quit")
        next_step = next((str(i) for i, step in enumerate(STEPS, 1) if step not in done), "q")
        choice = input(f"Choose [{next_step}]: ").lower().strip() or next_step
        if choice == "q":
            return
        if choice == "1":
            print(info[0], info[1], sep="\n")
            if args.model:
                explain(args, info, "Explain when a beginner might need this package.")
        elif choice == "2":
            print(examples(args.package, info[2]))
        elif choice == "3":
            print(f"Which previews changes without installing {args.package}?")
            print(f"1 apt-get install {args.package}\n2 apt-get -s install {args.package}")
            if input("Answer: ").strip() != "2":
                print("Try again. Look for the simulation flag.")
                continue
            print("Correct. -s simulates the transaction. Review removals before proceeding.")
        elif choice == "4":
            previous = None
            while question := input("Ask (blank returns to menu): ").strip():
                previous = (question, explain(args, info, question, previous))
            continue
        elif choice == "5":
            print(inspect_versions(args.package))
            continue
        else:
            print("Choose 1, 2, 3, 4 or q.")
            continue
        done.add(STEPS[int(choice) - 1])
        save_progress(path, done)


def main(argv=None):
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", help="Debian package or docker (docker.io)")
    parser.add_argument("--ask", help="answer one question without changing progress")
    parser.add_argument("--model", help="explicitly enable a model on the local OpenAI-compatible server")
    parser.add_argument("--port", type=int, default=11434, help="loopback server port (default 11434)")
    parser.add_argument("--state-dir", type=Path, default=base / "cx" / "tutor")
    parser.add_argument("--no-save", action="store_true", help="skip reading and saving progress")
    parser.add_argument("--reset", action="store_true", help="start this lesson again")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", args.package) or not 1 <= args.port <= 65535:
        parser.error("expected a Debian package name and a port between 1 and 65535")
    if args.package == "docker":
        args.package = "docker.io"
    info = lesson(args.package)
    if not info:
        print(f"No local description for {args.package}. Try docker, git or nginx.", file=sys.stderr)
        return 1
    if args.ask is not None:
        explain(args, info, args.ask)
    else:
        try:
            session(args, info, None if args.no_save else args.state_dir / (args.package + ".json"))
        except (EOFError, KeyboardInterrupt):
            print()
    return 0


if __name__ == "__main__":
    sys.exit(main())

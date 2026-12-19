#!/usr/bin/env python3
# SPDX-License-Identifier: BUSL-1.1
"""Explore a Debian package. This tutor displays examples and never runs them."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import NamedTuple


class Lesson(NamedTuple):
    concept: str
    example: str
    practice: str
    verify: str
    question: str
    answer: str


LESSONS = {
    "docker.io": Lesson(
        "Docker runs applications in containers. Linux containers share the host kernel. "
        "Each virtual machine (VM) boots its own guest kernel and can run many applications.",
        "NGINX and Redis can share one VM's guest kernel or run in two containers on the same "
        "Linux host sharing its kernel while keeping separate filesystems.",
        "Prefer trusted images pinned by digest. Access to the rootful Docker daemon can grant "
        "root privileges. Check the client before trying any image.",
        "docker --version",
        "A Linux container normally uses (a) its own VM kernel or (b) the host kernel?", "b"),
    "git": Lesson(
        "Git records snapshots of a project. A commit records the staged changes in your local repository.",
        "If you stage README.md and leave changes to app.py unstaged, a plain git commit records "
        "the staged README.md changes and leaves the app.py edits in your working tree.",
        "Inspect git diff --cached before committing. Keep credentials out of the repository.",
        "git --version",
        "Which records a staged snapshot locally? (a) git commit or (b) git fetch?", "a"),
    "nginx": Lesson(
        "NGINX serves web content and can forward requests to an application as a reverse proxy.",
        "For example, NGINX can serve a static home page and forward /api requests to a Python server.",
        "Installation may start a public service. Check listening ports and test configuration "
        "with nginx -t using appropriate permissions before reloading.",
        "nginx -v",
        "Which checks the configuration? (a) nginx -t or (b) nginx -v?", "a"),
    "python3": Lesson(
        "Python 3 is an interpreter. A virtual environment isolates a project's Python packages.",
        "Two projects can use different versions of a library by giving each its own .venv directory.",
        "Use python3 -m venv .venv in your project with python3-venv installed. "
        "Keep project dependencies out of the system interpreter.",
        "python3 --version",
        "Where should project libraries go? (a) system Python or (b) a virtual environment?", "b"),
}


def clean(text):
    return "".join(c for c in text if c.isprintable() or c == "\n").strip()


def lesson_for(package):
    if package in LESSONS:
        return LESSONS[package]
    # Consult only local APT metadata. Require an exact package match.
    record = subprocess.run(
        ["apt-cache", "show", "--no-all-versions", "--", package],
        capture_output=True, check=True, timeout=5, encoding="utf-8", errors="replace",
    ).stdout.split("\n\n", 1)[0]
    summary = re.search(r"^Description(?:-(?!md5:)[\w@.-]+)?: (.+)$", record, re.M)
    if f"Package: {package}" not in record.splitlines() or not summary:
        raise ValueError("missing package description")
    return Lesson(
        f"{package} — {clean(summary[1])[:300]}",
        f"Compare the Installed and Candidate lines in apt-cache policy {package} before changing it.",
        "Check the candidate version and source with apt-cache policy. Prefer trusted archives.",
        f"dpkg-query -W {package}",
        "Which shows the candidate version? (a) apt-get clean or (b) apt-cache policy?", "b")


def open_progress(no_save):
    if no_save:
        return sqlite3.connect(":memory:")
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    if not root.is_absolute():
        root = Path.home() / ".local/state"
    folder = root / "cx" / "tutor"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return sqlite3.connect(folder / "progress.sqlite3")


def complete(model, port, instructions, conversation, labels):
    # Use only the loopback endpoint. Do not follow redirects or use proxy settings.
    schema = {
        "type": "object", "additionalProperties": False, "required": ["card", "answer"],
        "properties": {"card": {"type": "string", "enum": [*labels, "OTHER"]},
                       "answer": {"type": "string"}},
    }
    payload = {"model": model, "stream": False, "max_tokens": 256, "temperature": 0,
               "response_format": {"type": "json_schema", "json_schema": {
                   "name": "tutor_reply", "strict": True, "schema": schema}},
               "messages": [{"role": "system", "content": instructions}, *conversation]}
    client = HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        client.request("POST", "/v1/chat/completions", body=json.dumps(payload).encode(),
                       headers={"Content-Type": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            raise ValueError("request failed")
        data = response.read(65537)
        if len(data) > 65536:
            raise ValueError("oversized response")
        choice = json.loads(data)["choices"][0]
        if not isinstance(choice, dict) or choice.get("finish_reason") not in (None, "stop"):
            raise ValueError("incomplete answer")
        answer = choice["message"]["content"]
        if not isinstance(answer, str) or len(answer) > 2000 or not clean(answer):
            raise ValueError("invalid answer")
        return json.loads(answer)
    finally:
        client.close()


def explain(model, port, package, lesson, question, history, *, example=False):
    # Route covered questions to stable lesson material before attempting free-form generation.
    cards = {"CONCEPT": lesson.concept, "EXAMPLE": lesson.example, "PRACTICE": lesson.practice,
             "VERIFY": f"Check with: {lesson.verify}"}
    reference = "\n".join(f"{label}: {text}" for label, text in cards.items())
    instructions = (
        f"Teach a beginner about {package} on Debian. Return JSON with card and answer. "
        "If a lesson card answers the question, select that card and leave answer empty. "
        "For a concrete example select EXAMPLE. For other questions select OTHER and write "
        "a direct answer in one to three sentences. If unsure, say so. Never claim to run "
        "commands or solicit secrets.\n" + reference
    )
    turn = {"role": "user", "content": question}
    try:
        # Concepts and best practices are already visible when asking for the guided example.
        allowed = {"EXAMPLE": lesson.example} if example else cards
        result = complete(model, port, instructions, [*history, turn], allowed)
        if result["card"] == "OTHER":
            answer = result["answer"]
            if not isinstance(answer, str) or not clean(answer):
                raise ValueError("missing answer")
            answer = clean(answer)
            print("Tutor (AI, verify before use):", answer)
        else:
            answer = allowed[result["card"]]
            print("Tutor (lesson):", answer)
    except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError, RecursionError):
        print("Model unavailable. Check the local server and model name or use the offline lesson.")
        return
    history.extend([turn, {"role": "assistant", "content": answer}])
    del history[:-4]  # Retain at most two exchanges, only for this session.


def examples(package, lesson):
    print(lesson.example)
    print(f"""1. Check the source and candidate version.
   apt-cache policy {package}
2. Preview dependencies and look for removals.
   apt-get --simulate --no-remove install {package}
3. Only after reviewing the plan, install in your own test environment.
   sudo apt-get --no-remove install {package}
4. Verify the result.
   {lesson.verify}
Tip: {lesson.practice}""")


def quiz(lesson):
    questions = [
        (lesson.question, lesson.answer, f"{lesson.concept} {lesson.practice}"),
        ("Preview installation first with (a) --simulate or (b) --yes?", "a",
         "--simulate previews the plan. --yes may approve real changes."),
    ]
    score = 0
    for prompt, correct, reason in questions:
        print(prompt)
        answer = input("a/b > ").strip().lower()
        while answer not in ("a", "b"):
            answer = input("Choose a or b > ").strip().lower()
        score += answer == correct
        print("Correct." if answer == correct else f"Review ({correct}):", reason)
    print(f"Score: {score}/2")
    return score


def teach(db, args, lesson):
    package = args.package
    history = []
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS progress_v1 (
            package TEXT PRIMARY KEY, concepts INTEGER DEFAULT 0, examples INTEGER DEFAULT 0,
            attempts INTEGER DEFAULT 0, best INTEGER DEFAULT 0)""")
        db.execute("INSERT OR IGNORE INTO progress_v1(package) VALUES (?)", (package,))
    print(f"{package} tutorial | Examples are for reading only.")
    if args.model:
        print("AI enabled. Questions and lesson context go to your configured local server. Omit secrets.")
    while True:
        concepts, seen, attempts, best = db.execute(
            "SELECT concepts, examples, attempts, best FROM progress_v1 WHERE package=?", (package,)
        ).fetchone()
        print(f"\n{concepts + seen + (best == 2)}/3 steps | attempts {attempts} | best {best}/2")
        steps = (concepts, seen, best == 2)
        todo = next((str(i) for i, done in enumerate(steps, 1) if not done), "q")
        print(f"1. Concepts {'[done]' if concepts else ''}   2. Examples {'[done]' if seen else ''}   "
              f"3. Practice {'[passed]' if best == 2 else ''}   4. Ask   q. Quit")
        choice = input(f"Choose (Enter for {todo}) > ").strip().lower() or todo
        if choice == "q":
            return
        if choice == "1":
            print(lesson.concept, lesson.practice)
            if args.model:
                explain(args.model, args.port, package, lesson, "Show me a concrete example.",
                        history, example=True)
            with db:
                db.execute("UPDATE progress_v1 SET concepts=1 WHERE package=?", (package,))
        elif choice == "2":
            examples(package, lesson)
            with db:
                db.execute("UPDATE progress_v1 SET examples=1 WHERE package=?", (package,))
        elif choice == "3":
            score = quiz(lesson)
            with db:
                db.execute("UPDATE progress_v1 SET attempts=attempts+1, best=max(best, ?) WHERE package=?",
                           (score, package))
        elif choice == "4":
            if not args.model:
                print("For live Q&A, restart with --model NAME and a running local model server.")
                continue
            while question := clean(input("You (blank for menu) > ")):
                if len(question) > 1000:
                    print("Limit each question to 1000 characters.")
                    continue
                explain(args.model, args.port, package, lesson, question, history)
        else:
            print("Choose 1, 2, 3, 4 or q.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", help="Debian binary package name (docker maps to docker.io)")
    parser.add_argument("--no-save", action="store_true", help="keep progress only for this session")
    parser.add_argument("--model", help="enable AI via a local OpenAI-compatible server using this model")
    parser.add_argument("--port", type=int, default=11434, help="local server port (default: 11434)")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9.+-]{1,199}", args.package):
        parser.error("expected a Debian binary package name")
    if not 1 <= args.port <= 65535:
        parser.error("expected a port between 1 and 65535")
    if args.model is not None and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,199}", args.model):
        parser.error("expected a model name")
    if args.package == "docker":
        args.package = "docker.io"
    try:
        lesson = lesson_for(args.package)
    except (OSError, subprocess.SubprocessError, ValueError):
        print("Check the package name and local APT metadata or try docker, git, nginx or python3.",
              file=sys.stderr)
        return 1
    try:
        with closing(open_progress(args.no_save)) as db:
            teach(db, args, lesson)
    except (EOFError, KeyboardInterrupt):
        print()
    except (OSError, sqlite3.Error):
        print("Cannot access progress. Check your state directory or use --no-save.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

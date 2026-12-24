# SPDX-License-Identifier: BUSL-1.1
"""Resolve installation goals to a preview of the distribution's stack templates."""

from __future__ import annotations

import http.client
import json
import re
from dataclasses import dataclass

from collection_manager import CollectionError, packages_for_plan

# Aliases select whole stacks. Never interpret the request as APT arguments.
ALIASES = {
    "devops": r"devops|docker|ansible",
    "lamp": r"lamp|apache2?|php|mariadb",
    "mean": r"mean|angular",
    "mern": r"mern|react(?:\.js)?",
    "ml": r"ml|machine learning|scikit-learn|pandas|numpy",
    "postgres": r"postgres(?:ql)?",
}


@dataclass(frozen=True)
class Choice:
    options: tuple[str, ...]
    question: str = ""


def suggest_stack(goal, catalog, model, port):
    """Ask a local OpenAI-compatible server for one *unconfirmed* catalog key."""
    schema = {
        "type": "object",
        "properties": {"stack": {"type": "string", "enum": [*catalog, "unknown"]}},
        "required": ["stack"],
        "additionalProperties": False,
    }
    stacks = "\n".join(f"{name}: {stack.description}" for name, stack in catalog.items())
    prompt = (
        "Choose one stack for the user goal. Choose unknown if none fits. "
        "Return only JSON with a stack field.\n" + stacks
    )
    body = json.dumps({
        "model": model,
        "stream": False,
        "temperature": 0,
        "max_tokens": 48,
        "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": goal}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "stack_choice", "strict": True, "schema": schema},
        },
    })
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        connection.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            return None
        raw = response.read(65537)
        if len(raw) > 65536:
            return None
        data = json.loads(raw)
        choice = json.loads(data["choices"][0]["message"]["content"])
        if isinstance(choice, dict) and set(choice) == {"stack"} and choice["stack"] in catalog:
            return choice["stack"]
    except (OSError, http.client.HTTPException, ValueError, LookupError, TypeError, RecursionError):
        # A local model is an optional hint. Failure leaves a question for the user.
        return None
    finally:
        connection.close()


ACCELERATOR = r"gpus?|cuda|nvidia|cudnn|pytorch|tensorflow"
VERSION = re.compile(r"(?:\s+(?:version\s+)?|\s*[@=:-]\s*)v?\d+(?:\.\d+)*\b")
CATEGORIES = {
    r"node(?:\.js|js)?|javascript|express": Choice(("mean", "mern"), "Angular (mean) or React (mern)?"),
    r"web|website": Choice(("lamp", "mean", "mern"), "PHP (lamp), Angular (mean) or React (mern)?"),
    r"database|db|sql": Choice(("postgres", "lamp"), "PostgreSQL or MariaDB as part of LAMP?"),
}


def classify(goal, catalog, model, port):
    """Return the requested components and any limits to confirm after selection."""
    text = goal.casefold()
    exclusions = r"\b(no|not|without|except|remove|uninstall|don['’]t|exclud(?:e[ds]?|ing)|avoid|omit)\b"
    if re.search(exclusions, text):
        return [Choice(tuple(catalog), "I can't apply exclusions or removals. Which whole stack?")], {}

    hits, limits = [], {}
    patterns = {pattern: Choice((name,)) for name, pattern in ALIASES.items() if name in catalog}
    patterns[ACCELERATOR] = Choice(("ml",))
    patterns.update(CATEGORIES)
    for pattern, choice in patterns.items():
        for match in re.finditer(rf"\b(?:{pattern})\b", text):
            hits.append((match.start(), choice))
            if VERSION.match(text, match.end()):
                for name in choice.options:
                    limits[name] = "The requested version cannot be pinned. Use the manifest defaults?"
    if re.search(rf"\b(?:{ACCELERATOR})\b", text):
        limits["ml"] = "Only a CPU ml stack is available. " + limits.get("ml", "Accept that limitation?")

    ordered = list(dict.fromkeys(choice for _, choice in sorted(hits, key=lambda hit: hit[0])))
    if re.search(r"\b(?:or|either)\b", text):
        options = tuple(dict.fromkeys(name for c in ordered for name in c.options))
        return [Choice(options if len(options) > 1 else tuple(catalog), "Which alternative?")], limits
    if ordered:
        # "React" satisfies "Node.js", while "PostgreSQL" still needs its own step.
        choices = [c for c in ordered if not any(set(other.options) < set(c.options) for other in ordered)]
        return choices, limits

    hint = suggest_stack(goal, catalog, model, port) if model else None
    reason = f"Local model suggests {hint}." if hint else "No clear match."
    return [Choice(tuple(catalog), f"{reason} Which stack?")], {}


def resolve(request, catalog, replies, interactive, model, port):
    """Resolve one question at a time, retaining earlier choices for this plan."""
    parts = re.split(r"[,;]|\b(?:and(?:\s+then)?|then|plus)\b", request, flags=re.IGNORECASE)
    goals = [part.strip() for part in parts if part.strip()]
    if not goals:
        raise CollectionError("Give at least one installation goal")
    answers = iter(replies)
    selected = []

    def ask(goal, choice):
        options = [name for name in choice.options if name in catalog]
        prompt = f"{goal!r} — {choice.question} [{', '.join([*options, 'skip'])}]"
        reply = next(answers, None)
        if reply is None and interactive:
            if selected:
                print("Selected so far:", ", ".join(selected))
            try:
                reply = input(prompt + " ")
            except EOFError:
                return None
        if reply is None:
            print(f"{prompt}\nAppend --reply NAME to answer or use --interactive.")
            return None
        name = reply.strip().casefold()
        if name != "skip" and name not in options:
            raise CollectionError(f"{prompt}\nInvalid choice {name!r}")
        return name

    for goal in goals:
        choices, limits = classify(goal, catalog, model, port)
        for choice in choices:
            name = ask(goal, choice) if choice.question else choice.options[0]
            if name in limits:
                name = ask(goal, Choice((name,), limits[name]))
            if name is None:
                return None
            if name != "skip" and name not in selected:
                selected.append(name)
    if next(answers, None) is not None:
        raise CollectionError("More replies than questions")
    return selected


def preview(args, catalog, machine, incompatibilities):
    """Only validated local manifests supply packages and hardware requirements."""
    names = resolve(args.request, catalog, args.reply, args.interactive, args.model, args.port)
    if names is None:
        return 2
    if args.interactive:
        while True:
            print("Selected:", ", ".join(names))
            try:
                more = input("Add another goal (Enter to finish): ").strip()
            except EOFError:
                break
            if not more:
                break
            extra = resolve(more, catalog, [], True, args.model, args.port)
            if extra is None:
                return 2
            names.extend(n for n in extra if n not in names)
    if not names:
        raise CollectionError("No stacks selected")
    stacks = [catalog[name] for name in names]
    packages = packages_for_plan(stacks)
    problems = []
    print("Preview only. No packages will be installed.")
    for index, stack in enumerate(stacks, 1):
        print(f"{index}. {stack.name} — {stack.description}")
        problems.extend(f"{stack.name}: {p}" for p in incompatibilities(stack, machine))
    if problems:
        raise CollectionError("\n".join(problems))
    duplicates = sum(len(stack.packages) for stack in stacks) - len(packages)
    if duplicates:
        print(f"Combine these stacks to avoid {duplicates} repeated package requests.")
    print(f"Packages ({len(packages)}):", *packages)
    return 0

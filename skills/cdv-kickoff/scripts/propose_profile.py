#!/usr/bin/env python3
"""Propose the run profile of a request from its signals (step 2 of cdv-kickoff).

    propose_profile.py --signals <json | file | -> [--answer key=value ...] [--out <file>]

The signals are a JSON object the kickoff fills from the request and the repository; every key
below is required, and an unknown key, a missing key or a value outside its set exits 2 naming
the key, with nothing on stdout. Each `--answer` is the developer's answer on the question screen:
it sets that run profile key, and every key that follows from it is derived again (an answer
`track=urgent` also changes the planning, the builder, the review...); `optional=none` declines
every optional step; `after_pr=merge-and-deploy` with `after_pr_sentence=<his words>` records what
happens after the pull request. `urgent` is never derived: the developer chooses it. `workspace` is
always `worktree` and cannot be answered. Answers that contradict each other (a merge with no
sentence, `approved_by=judge` with a merge) exit 2. The run profile goes to stdout in the flat
format of door 1, or into the file of `--out` (nothing on stdout then); `run_profile.py validate`
accepts it.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # nothing written beside the vendored scripts
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_common import (  # noqa: E402
    AFTER_PR_STOP,
    BAD_INPUT,
    INVESTIGATE,
    OK,
    OPTIONAL_STEPS,
    RUN_LISTS,
    RUN_OPTIONAL,
    RUN_SCALARS,
    SLUG_RE,
    STAGES,
    TEXT,
    ScriptError,
    render,
)
from run_profile import validate_text  # noqa: E402

# The set of every key an answer may set, scalar or after-PR.
ALLOWED = dict(RUN_SCALARS, **RUN_OPTIONAL)

BOOL = "bool"
COUNT = "count"
# The repositories that change: their names (each its `profile.repo_name`), which is what tells the
# kickoff that a request belongs to another repository; a bare count, as written before, still reads.
REPOSITORIES = "repositories"
# Signal -> its set. A tuple is an enum; `count` a whole number >= its minimum.
SIGNALS = {
    "feature": "slug",
    "intent": ("build", "investigate"),
    "files_estimate": (COUNT, 0),
    "migration": ("none", "schema", "data"),
    "new_screen": BOOL,
    "screen_audience_other": BOOL,
    "changes_existing_screen": BOOL,
    "appearance_decision": BOOL,
    "external_integration": "list",
    "external_integration_changed": BOOL,
    "access_kernel": BOOL,
    "money_or_contract": BOOL,
    "one_way_door": BOOL,
    "repositories": REPOSITORIES,
    "origin": ("card", "chat-thread", "brief", "direct"),
    "waiting_reply": BOOL,
    "owner_must_validate": BOOL,
    "no_precedent": BOOL,
}

# The keys an answer on the screen (or the developer's words) may set; the others follow from them.
# `workspace` is not one: every run is proposed in a worktree (D8).
ANSWERABLE = [
    "track",
    "mode",
    "planning",
    "builder",
    "builder_role",
    "verify_rounds",
    "fault_injection",
    "review",
    "qa",
    "optional",
    "after_pr",
    "after_pr_sentence",
    "approved_by",
]
# The tracks with no plan file: the request and the developer's answers are the spec.
NO_PLAN_TRACKS = ("small", "urgent")


def check_signals(signals):
    if not isinstance(signals, dict):
        raise ScriptError("signals: must be a JSON object")
    for key in signals:
        if key not in SIGNALS:
            raise ScriptError(f"signals: unknown key `{key}` (known: {', '.join(SIGNALS)})")
    for key, kind in SIGNALS.items():
        if key not in signals:
            raise ScriptError(f"signals: missing key `{key}`")
        value = signals[key]
        if kind == BOOL:
            ok = isinstance(value, bool)
        elif kind == "list":
            ok = isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)
        elif kind == "slug":
            ok = isinstance(value, str) and bool(SLUG_RE.match(value))
        elif kind == REPOSITORIES:
            ok = repository_count(value) >= 1
        elif kind[0] == COUNT:
            ok = isinstance(value, int) and not isinstance(value, bool) and value >= kind[1]
        else:
            ok = value in kind
        if not ok:
            raise ScriptError(f"signals: `{key}` has the value {json.dumps(value)}, outside its set ({describe(kind)})")


def repository_count(value):
    """How many repositories the signal holds: the length of a list of names, or a count; 0 when it
    is neither."""
    if isinstance(value, list):
        return len(value) if all(isinstance(v, str) and v.strip() for v in value) else 0
    if isinstance(value, int) and not isinstance(value, bool):
        return max(value, 0)
    return 0


def describe(kind):
    if kind == BOOL:
        return "true or false"
    if kind == REPOSITORIES:
        return "the names of the repositories that change, as a list, or a whole number from 1"
    if kind == "list":
        return "a list of names"
    if kind == "slug":
        return "a kebab-case slug"
    if kind[0] == COUNT:
        return f"a whole number from {kind[1]}"
    return ", ".join(kind)


def parse_answers(pairs):
    answers = {}
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or key not in ANSWERABLE:
            raise ScriptError(f"answer: `{key}` cannot be answered (answerable: {', '.join(ANSWERABLE)})")
        if key == "optional":
            items = [v.strip() for v in value.split(",") if v.strip()]
            if items == ["none"]:
                items = []  # the developer declined every optional step
            for item in items:
                if item not in OPTIONAL_STEPS:
                    raise ScriptError(f"answer: optional step `{item}` is not one of {', '.join(OPTIONAL_STEPS)}")
            answers[key] = items
        elif ALLOWED[key] == TEXT:
            if not value or "\n" in value or "\r" in value:
                raise ScriptError(f"answer: `{key}` takes the developer's words on one line")
            answers[key] = value
        else:
            if value not in ALLOWED[key]:
                raise ScriptError(f"answer: `{key}={value}` is outside its set ({', '.join(ALLOWED[key])})")
            answers[key] = value
    return answers


def big_signal(s):
    return (
        (s["new_screen"] and s["screen_audience_other"])
        # an integration only read from, with nothing exchanged changed, does not make a run big (D9)
        or (bool(s["external_integration"]) and s["external_integration_changed"])
        or s["access_kernel"]
        or repository_count(s["repositories"]) > 1
        or s["migration"] == "data"
    )


def propose(s, answers=None):
    """The run profile values for the signals, with the screen's answers applied."""
    answers = answers or {}

    def pick(key, derived):
        return answers.get(key, derived)

    if big_signal(s):
        track = "big"
    elif s["files_estimate"] <= 3 and s["migration"] == "none" and not s["new_screen"]:
        track = "small"
    else:
        track = "medium"
    track = pick("track", track)
    no_plan = track in NO_PLAN_TRACKS

    if s["intent"] == "investigate":
        mode = "investigate"
    else:
        mode = "autonomous" if no_plan else "plan-then-build"
    mode = pick("mode", mode)
    planning = pick("planning", "none" if no_plan else "tlc-spec-lean")
    risk = s["access_kernel"] or s["money_or_contract"] or s["one_way_door"]
    screen = s["new_screen"] or s["changes_existing_screen"]
    if not screen:
        qa = "none"
    elif s["external_integration"]:
        qa = "browser-external-test-records"
    else:
        qa = "browser-local"

    optional = []
    if s["origin"] == "chat-thread" or s["waiting_reply"]:
        optional.append("slack-draft")
    if s["appearance_decision"] or s["changes_existing_screen"]:
        optional.append("mock-before-after")
    if s["new_screen"] and s["screen_audience_other"]:
        optional.append("blind-judges")
    if s["owner_must_validate"]:
        optional.append("validation-page")

    values = {
        "schema": "1",
        "feature": s["feature"],
        "track": track,
        "mode": mode,
        "planning": planning,
        "workspace": "worktree",  # every run starts in a fresh worktree; `main` only validates
        "builder": pick("builder", "inline" if no_plan else "child"),
        "builder_role": pick("builder_role", "builder_risk" if risk else "builder"),
        "verify_rounds": pick("verify_rounds", "1"),  # one round on every track
        "fault_injection": pick("fault_injection", "true" if risk else "false"),
        # urgent keeps both readers; only small skips the code review
        "review": pick("review", "none" if track == "small" else "bugs-and-regressions"),
        "qa": pick("qa", qa),
        "unattended": "own-test-records",
        "after_pr": pick("after_pr", AFTER_PR_STOP),  # the proposed answer: stop at the open pull request
        "approved_by": pick("approved_by", "user"),
        "optional": pick("optional", optional),
    }
    if "after_pr_sentence" in answers:
        values["after_pr_sentence"] = answers["after_pr_sentence"]
    if mode == INVESTIGATE:
        chain = [INVESTIGATE]
    else:
        chain = [stage for stage in STAGES if stage != "research"]
        if track == "big" and s["no_precedent"]:
            chain.insert(0, "research")
    values["chain"] = chain
    values["stops"] = {
        "plan-then-build": ["plan-approval", "external-write", "production-write"],
        "autonomous": ["external-write", "production-write"],
        "step-by-step": list(chain),
        "investigate": ["report"],
    }[mode]
    return values


def read_signals(arg):
    if arg == "-":
        text = sys.stdin.read()
    elif arg.lstrip().startswith("{"):
        text = arg
    else:
        try:
            text = Path(arg).read_text(encoding="utf-8")
        except OSError as error:
            raise ScriptError(f"signals: cannot read {arg}: {error.strerror}") from error
    try:
        return json.loads(text)
    except ValueError as error:
        raise ScriptError(f"signals: not JSON ({error})") from error


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--signals", required=True, help="the signals object: inline JSON, a file, or - for stdin")
    parser.add_argument("--answer", action="append", metavar="KEY=VALUE", help="an answer of the question screen")
    parser.add_argument("--out", metavar="FILE", help="write the run profile to FILE instead of stdout")
    args = parser.parse_args(argv)
    try:
        signals = read_signals(args.signals)
        check_signals(signals)
        answers = parse_answers(args.answer)
        text = render(propose(signals, answers), list(RUN_SCALARS) + list(RUN_OPTIONAL), list(RUN_LISTS))
        problems = validate_text(text)
        if problems:  # answers that contradict each other (a judge with a merge, a merge with no words)
            raise ScriptError("answer: " + problems[0].split(": ", 1)[1])
        if args.out:
            write_out(Path(args.out), text)
    except ScriptError as error:
        print(f"propose_profile: {error}", file=sys.stderr)
        return BAD_INPUT
    if not args.out:
        sys.stdout.write(text)
    return OK


def write_out(path, text):
    """The run profile into `path`, whole or not at all: a temporary file beside it, then a rename."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError as error:
        raise ScriptError(f"--out: cannot write {path}: {error.strerror}") from error


if __name__ == "__main__":
    sys.exit(main())

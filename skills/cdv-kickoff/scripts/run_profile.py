#!/usr/bin/env python3
"""Validate a run profile file (door 1 of the kickoff plan).

    run_profile.py validate <file>

Prints one line per error, `<file>:<line>: <key>: <problem>`, and exits 1 when there is any; exits
0 when the file is valid and 2 when it cannot be read. A run profile is flat `key: value` lines and
`- item` lists: every scalar key of door 1, the lists `optional`, `stops` and `chain`, the optional
after-PR keys (`after_pr`, `after_pr_sentence`, `approved_by`; absent = `stop` and `user`), and
optional role lines `role_<role>: <account> <model alias> <effort>` that win over the repository
profile's line for this run. No other key is accepted. An `after_pr` other than `stop` needs
`after_pr_sentence`, and is refused with `approved_by: judge`.

It also refuses a private key (`voice_guide`) set in the committed `profile.yaml` of the repository
the run belongs to: one line naming that file and the line, exit 1. The same key in the machine
file or in `profile.local.yaml` is accepted.
"""

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # nothing written beside the vendored scripts
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_common import (  # noqa: E402
    AFTER_PR_STOP,
    ALL_STAGES,
    BAD_INPUT,
    EFFORTS,
    INVALID,
    INVESTIGATE,
    OK,
    ROLE_KEYS,
    RUN_LISTS,
    RUN_OPTIONAL,
    RUN_SCALARS,
    SLUG_RE,
    STAGES,
    TEXT,
    parse_lines,
    private_key_line,
    private_key_problems,
    profile_root,
)


def check_role_line(value):
    words = value.split()
    if len(words) != 3:
        return "must be `<account> <model alias> <effort>`"
    _account, alias, effort = words
    if alias == "inherit":
        return "the model alias `inherit` is not allowed: name the model"
    if effort not in EFFORTS:
        return f"effort `{effort}` is not one of {', '.join(EFFORTS)}"
    return None


def check_chain(items):
    if not items:
        return "the chain is empty"
    if len(set(items)) != len(items):
        return "a stage is listed twice"
    if INVESTIGATE in items:
        return None if items == [INVESTIGATE] else "`investigate` is a chain of its own"
    order = [STAGES.index(item) for item in items]
    if order != sorted(order):
        return "stages out of order: " + ", ".join(STAGES)
    return None


def validate_text(text):
    """The problems of a run profile text, each `<line>: <key>: <problem>`; [] when valid."""
    entries, errors = parse_lines(text)
    problems = [f"{number}: {message}" for number, message in errors]
    seen = {}
    for number, key, value in entries:
        if key in seen:
            problems.append(f"{number}: {key}: duplicate key (first on line {seen[key]})")
            continue
        seen[key] = number
        if key in RUN_SCALARS:
            if isinstance(value, list):
                problems.append(f"{number}: {key}: must be a value, not a list")
                continue
            allowed = RUN_SCALARS[key]
            if allowed == "slug":
                if not SLUG_RE.match(value):
                    problems.append(f"{number}: {key}: `{value}` is not a kebab-case slug")
            elif value not in allowed:
                problems.append(f"{number}: {key}: `{value}` is not one of {', '.join(allowed)}")
        elif key in RUN_OPTIONAL:
            allowed = RUN_OPTIONAL[key]
            if isinstance(value, list):
                problems.append(f"{number}: {key}: must be a value, not a list")
            elif allowed == TEXT:
                if not value.strip():
                    problems.append(f"{number}: {key}: empty: write the developer's words")
            elif value not in allowed:
                problems.append(f"{number}: {key}: `{value}` is not one of {', '.join(allowed)}")
        elif key in RUN_LISTS:
            if not isinstance(value, list):
                problems.append(f"{number}: {key}: must be a list of `- item` lines")
                continue
            for item in value:
                if item not in RUN_LISTS[key]:
                    problems.append(f"{number}: {key}: `{item}` is not one of {', '.join(RUN_LISTS[key])}")
            if key == "chain":
                message = check_chain(value)
                if message:
                    problems.append(f"{number}: chain: {message}")
        elif key in ROLE_KEYS:
            message = "must be a value, not a list" if isinstance(value, list) else check_role_line(value)
            if message:
                problems.append(f"{number}: {key}: {message}")
        else:
            problems.append(f"{number}: {key}: unknown key")
    for key in list(RUN_SCALARS) + list(RUN_LISTS):
        if key not in seen:
            problems.append(f"0: {key}: missing key")
    stops = dict((k, v) for _n, k, v in entries if k in ("stops", "chain") and isinstance(v, list))
    if "stops" in stops and "chain" in stops:
        for item in stops["stops"]:
            if item in ALL_STAGES and item not in stops["chain"]:
                problems.append(f"{seen['stops']}: stops: `{item}` is not a stage of the chain")
    problems += check_after_pr(entries, seen)
    return problems


def check_after_pr(entries, seen):
    """The after-PR keys together: a merge needs the developer's sentence, and a plan a judge
    approved stops at the open pull request (D20, D21)."""
    values = {key: value for _n, key, value in entries if key in RUN_OPTIONAL and isinstance(value, str)}
    after_pr = values.get("after_pr", AFTER_PR_STOP)
    if after_pr == AFTER_PR_STOP or after_pr not in RUN_OPTIONAL["after_pr"]:
        return []  # nothing to merge, or the value is already reported
    line = seen["after_pr"]
    problems = []
    if values.get("approved_by") == "judge":
        problems.append(
            f"{line}: after_pr: `{after_pr}` with `approved_by: judge`: a plan a judge approved is built up to"
            f" the open pull request and no further (`after_pr: {AFTER_PR_STOP}`)"
        )
    if "after_pr_sentence" not in values:
        problems.append(f"{line}: after_pr_sentence: missing: `after_pr: {after_pr}` records the developer's words")
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate", help="validate a run profile file")
    validate.add_argument("file")
    args = parser.parse_args(argv)
    path = Path(args.file)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        print(f"run_profile: cannot read {path}: {error.strerror}", file=sys.stderr)
        return BAD_INPUT
    problems = validate_text(text)
    for problem in problems:
        print(f"{path}:{problem}")
    # A private key in the committed profile of the repository the run belongs to (the one holding
    # the run profile, else the one the command runs in) is a problem of the run too.
    root = profile_root(path.parent) or profile_root(Path.cwd())
    private = private_key_problems(root) if root else []
    for found in private:
        print(private_key_line(*found))
    if problems or private:
        print(f"run_profile: {len(problems) + len(private)} problem(s) in {path}", file=sys.stderr)
        return INVALID
    print(f"run_profile: {path} is valid")
    return OK


if __name__ == "__main__":
    sys.exit(main())

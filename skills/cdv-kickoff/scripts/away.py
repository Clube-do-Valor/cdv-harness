#!/usr/bin/env python3
"""Decide in the developer's place while the away flag is on, and give one list when they are back.

    away.py decide --question <text> [--option <text> ...] [--recommended <option>]
                   [--chosen <option> --judge <child id>] [--folder <work folder>]
    away.py approve-plan --judge <child id>
    away.py back
    (each also takes --root <repo> and --run <run profile>)

The away flag is door 4: `<state dir>/away`, one ISO 8601 UTC expiry line, set by `harness away`.
Every decision taken here is appended to `decisions.md` of the run's work folder as one line
`- D<n> · <UTC time> · <question> · taken: <option> · by: <who> · options: <list>`.

`decide` (before every question dialog): exit 3 when the flag is off - nothing is taken, the
question goes to the developer on the dialog. While it is on: with `--recommended`, that option is
taken and logged (exit 0); with no recommended option, exit 2 asking for a judge child, then again
with the judge's `--chosen` option and `--judge <child id>` (exit 0). An option outside `--option`
exits 2. With no run profile yet (the kickoff's screen), `--folder` names the work folder.

`approve-plan` (at the stop `plan-approval`): exit 3 when the flag is off. While it is on, the run
profile is rewritten with `approved_by: judge` and `after_pr: stop` (the merge and the deploy wait
for the developer), the approval is logged, and the build may start (exit 0).

`back` (at the start of every orchestrator turn): exit 3 while the flag is on. Once it is off,
prints one list of every decision logged since the last list, marks them listed, exit 0; prints
that there is nothing to list when there is none.
"""

import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True  # nothing written beside the vendored scripts
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_common import (  # noqa: E402
    AFTER_PR_STOP,
    AWAY_FORMAT,
    BAD_INPUT,
    OK,
    REFUSED,
    ROLE_KEYS,
    RUN_LISTS,
    RUN_OPTIONAL,
    RUN_SCALARS,
    ScriptError,
    away_until,
    find_run_profile,
    parse_lines,
    render,
    run_folder,
)
from run_profile import validate_text  # noqa: E402

DECISIONS = "decisions.md"
HEADER = (
    "# Decisions taken while the developer was away\n\n"
    "Appended by `away.py`; `away.py back` gives them as one list when the developer is back.\n\n"
)
ENTRY_RE = re.compile(r"^- D(\d+) ")
LISTED_RE = re.compile(r"^<!-- listed up to D(\d+) ")


def now_text():
    return datetime.now(timezone.utc).strftime(AWAY_FORMAT)


def one_line(text):
    return " ".join(str(text).split())


def away_or_refuse(what):
    """The expiry while away; ScriptError(3) when the developer is here (or the flag is unreadable:
    then the developer is asked, never guessed for)."""
    try:
        until = away_until()
    except ScriptError as error:
        raise ScriptError(f"{error}: treated as here - {what}", REFUSED) from error
    if until is None:
        raise ScriptError(f"away: off - {what}", REFUSED)
    return until


def work_folder(args):
    if getattr(args, "folder", None):
        folder = Path(args.folder)
        return folder if folder.is_absolute() else Path(args.root) / folder
    return run_folder(args.root, find_run_profile(args.root, args.run))


def entries(text):
    """(numbers of every entry, the highest number already listed)."""
    numbers, listed = [], 0
    for line in text.splitlines():
        entry, mark = ENTRY_RE.match(line), LISTED_RE.match(line)
        if entry:
            numbers.append(int(entry.group(1)))
        elif mark:
            listed = max(listed, int(mark.group(1)))
    return numbers, listed


def append(folder, line_or_lines):
    """Append to decisions.md (created with its header); returns the text of what was appended."""
    path = Path(folder) / DECISIONS
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    numbers, _listed = entries(text)
    lines = line_or_lines if isinstance(line_or_lines, list) else [line_or_lines]
    added, number = [], max(numbers, default=0)
    for line in lines:
        if line.startswith("- D "):
            number += 1
            line = f"- D{number} " + line[len("- D ") :]
        added.append(line)
    with path.open("a", encoding="utf-8") as handle:
        if not text:
            handle.write(HEADER)
        elif not text.endswith("\n"):
            handle.write("\n")
        handle.write("\n".join(added) + "\n")
    return added


def decision(question, taken, by, options):
    line = f"- D · {now_text()} · {one_line(question)} · taken: {one_line(taken)} · by: {by}"
    if options:
        line += " · options: " + ", ".join(one_line(o) for o in options)
    return line


def cmd_decide(args):
    options = args.option or []
    for flag, value in (("--recommended", args.recommended), ("--chosen", args.chosen)):
        if value is not None and options and value not in options:
            raise ScriptError(f"{flag}: `{value}` is not one of the --option values ({', '.join(options)})")
    if args.chosen is not None and not args.judge:
        raise ScriptError("--chosen: name the judge child that chose it with --judge <child id>")
    folder = work_folder(args)
    away_or_refuse("put the question to the developer on the question dialog")
    if args.recommended is not None:
        taken, by = args.recommended, "the recommended option"
    elif args.chosen is not None:
        taken, by = args.chosen, f"judge {one_line(args.judge)}"
    else:
        raise ScriptError(
            "no recommended option: start a judge child (role `judge`) with the question and its options,"
            " then run again with --chosen <its option> --judge <child id>"
        )
    [line] = append(folder, decision(args.question, taken, by, options))
    print(f"away: took `{one_line(taken)}` ({by}); logged as {line.split(' · ')[0][2:]} in {folder / DECISIONS}")
    return OK


def cmd_approve_plan(args):
    path = find_run_profile(args.root, args.run)
    away_or_refuse("the stop `plan-approval` is the developer's: ask on the question dialog")
    text = path.read_text(encoding="utf-8")
    parsed, errors = parse_lines(text)
    if errors or validate_text(text):
        raise ScriptError(f"{path}: invalid run profile, run `run_profile.py validate` first")
    values = {key: value for _n, key, value in parsed}
    was = values.get("after_pr", AFTER_PR_STOP)
    sentence = values.pop("after_pr_sentence", None)
    values["approved_by"] = "judge"
    values["after_pr"] = AFTER_PR_STOP
    scalars = list(RUN_SCALARS) + list(RUN_OPTIONAL) + [key for key in ROLE_KEYS if key in values]
    new = render(values, scalars, [key for key in RUN_LISTS if key in values])
    problems = validate_text(new)
    if problems:
        raise ScriptError(f"{path}: the approved profile would not validate ({problems[0]})")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(new, encoding="utf-8")
    tmp.replace(path)
    judge = f"judge {one_line(args.judge)}"
    lines = [decision("Approve the plan?", "approved", judge, [])]
    if was != AFTER_PR_STOP:
        said = f' ("{one_line(sentence)}")' if sentence else ""
        lines.append(decision(f"After the pull request: `{was}`{said} with a plan a judge approved?",
                              f"after_pr: {AFTER_PR_STOP}", f"the rule for a judge's approval ({judge})",
                              [was, AFTER_PR_STOP]))
    append(run_folder(args.root, path), lines)
    print(f"away: plan approved by {judge}; {path} records approved_by: judge, after_pr: {AFTER_PR_STOP}."
          " Start the build.")
    return OK


def cmd_back(args):
    try:
        until = away_until()
    except ScriptError:
        until = None  # an unreadable flag is no absence: the developer is asked from now on
    if until is not None:
        raise ScriptError(f"away: still away until {until.strftime(AWAY_FORMAT)} - no list yet", REFUSED)
    path = work_folder(args) / DECISIONS
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    numbers, listed = entries(text)
    new = [line for line in text.splitlines() if ENTRY_RE.match(line) and int(ENTRY_RE.match(line).group(1)) > listed]
    if not new:
        print("away: no decision logged since the last list")
        return OK
    print(f"away: {len(new)} decision(s) taken while you were away ({path}):")
    print("\n".join(new))
    append(path.parent, f"<!-- listed up to D{max(numbers)} at {now_text()} -->")
    return OK


def location(suppress):
    """--root and --run, accepted before or after the subcommand: the copies under a subcommand
    default to SUPPRESS so they never overwrite a value given before it."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--root", default=argparse.SUPPRESS if suppress else ".",
                        help="the repository root (default: the current directory)")
    parser.add_argument("--run", default=argparse.SUPPRESS if suppress else None,
                        help="the run profile, when the root holds several")
    return parser


def main(argv=None):
    common = location(suppress=True)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], parents=[location(suppress=False)])
    sub = parser.add_subparsers(dest="command", required=True)
    decide = sub.add_parser("decide", parents=[common], help="take the recommended option or a judge's while away")
    decide.add_argument("--question", required=True)
    decide.add_argument("--option", action="append", help="one option of the question (repeat)")
    decide.add_argument("--recommended", help="the option the question recommends")
    decide.add_argument("--chosen", help="the option a judge child chose")
    decide.add_argument("--judge", help="the judge child's id")
    decide.add_argument("--folder", help="the work folder, before the run profile exists")
    decide.set_defaults(func=cmd_decide)
    approve = sub.add_parser("approve-plan", parents=[common], help="record a judge's plan approval while away")
    approve.add_argument("--judge", required=True, help="the judge child's id")
    approve.set_defaults(func=cmd_approve_plan)
    back = sub.add_parser("back", parents=[common], help="one list of the decisions logged while away")
    back.add_argument("--folder", help="the work folder, when there is no run profile")
    back.set_defaults(func=cmd_back)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ScriptError as error:
        print(f"away: {error}" if not str(error).startswith("away") else str(error), file=sys.stderr)
        return error.code
    except OSError as error:
        print(f"away: {error}", file=sys.stderr)
        return BAD_INPUT


if __name__ == "__main__":
    sys.exit(main())

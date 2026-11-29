#!/usr/bin/env python3
"""The screenshot gallery of a run and the one answer the run waits for before the pull request.

    qa_gallery.py show [--screen-changed yes|no] [--root <repo>] [--dir <folder>] [--run <run profile>]
    qa_gallery.py answer (--fine | --problem <what is wrong>) [--root ...] [--dir ...] [--run ...]
    qa_gallery.py ready [--root ...] [--dir ...] [--run ...]

`show` writes `gallery.html` in the run's work folder, one figure per QA step of `qa-report.json`
(its screenshot and its line), and decides whether the run stops on it (D17):

- a screen changed (`--screen-changed`, else `new_screen` or `changes_existing_screen` of the work
  folder's `signals.json`) and the away flag is off: exit 0 - show the gallery to the developer and
  wait for one answer before the pull request;
- no screen changed: exit 3, no stop;
- the away flag on: exit 3, no stop; the gallery not shown is appended to `decisions.md`, so the
  list the developer gets when back carries it. A flag that cannot be read is taken as here.

`answer` records the developer's one answer to the gallery shown: `--fine` (exit 0, the pull
request may go on) or `--problem <text>` (exit 1: one fixer child with the answer, then the QA
re-shoots the steps and `show` runs again). An answer with no gallery waiting exits 3.

`ready` (before the pull request): exit 0 when no gallery waits (answered fine, or no stop); exit 3
while it waits for the answer or a problem waits for its fix and re-shot, or when `show` never ran.

The state lives in `gallery.json` of the work folder. Exit 2 on a bad argument, no work folder, no
signal to decide on, or no screenshot recorded. Standard library only.
"""

import argparse
import html
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from qa_common import BAD_INPUT, OK, ScriptError, add_location_args, read_list, work_folder  # noqa: E402
from qa_report import REPORT  # noqa: E402
from run_common import AWAY_FORMAT, REFUSED, away_until  # noqa: E402
from away import append, decision  # noqa: E402

PAGE = "gallery.html"
STATE = "gallery.json"
SIGNALS = "signals.json"
SCREEN_SIGNALS = ("new_screen", "changes_existing_screen")
PROBLEM = 1


def now_text():
    return datetime.now(timezone.utc).strftime(AWAY_FORMAT)


def one_line(text):
    return " ".join(str(text).split())


def read_state(folder):
    path = folder / STATE
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ScriptError(f"{path}: not an object")
    return data


def write_state(folder, state):
    path = folder / STATE
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def screen_changed(folder, given):
    """True when a screen changed: `--screen-changed`, else the screen signals of signals.json."""
    if given is not None:
        return given == "yes"
    path = folder / SIGNALS
    if not path.is_file():
        raise ScriptError(f"no {SIGNALS} in {folder}: pass --screen-changed yes|no")
    try:
        signals = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ScriptError(f"{path}: not JSON ({error})") from error
    if not isinstance(signals, dict) or not all(isinstance(signals.get(k), bool) for k in SCREEN_SIGNALS):
        raise ScriptError(f"{path}: {' and '.join(SCREEN_SIGNALS)} must be true or false")
    return any(signals[k] for k in SCREEN_SIGNALS)


def write_page(root, folder, steps):
    """gallery.html: one figure per step, the image linked relative to the work folder."""
    figures = []
    for number, step in enumerate(steps, start=1):
        shot = Path(step["screenshot"])
        shot = shot if shot.is_absolute() else Path(root) / shot
        src = Path(os.path.relpath(shot.resolve(), folder.resolve())).as_posix()
        caption = f"{number}. {step['what']} - expected: {step['expected']} - result: {step['result']}"
        if step.get("note"):
            caption += f" ({step['note']})"
        figures.append(
            f'<figure><img src="{html.escape(src, quote=True)}" alt="step {number}">'
            f"<figcaption>{html.escape(caption)}</figcaption></figure>"
        )
    page = (
        "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>QA gallery</title>\n"
        "<style>body{font-family:system-ui,sans-serif;margin:16px;background:#fff;color:#111}"
        "figure{margin:0 0 24px}img{max-width:100%;border:1px solid #ccc}"
        "@media (prefers-color-scheme: dark){body{background:#111;color:#eee}img{border-color:#444}}</style>\n"
        "</head><body>\n<h1>QA gallery</h1>\n" + "\n".join(figures) + "\n</body></html>\n"
    )
    path = folder / PAGE
    path.write_text(page, encoding="utf-8")
    return path


def away_now():
    """The expiry while away, else None; a flag that cannot be read is taken as here."""
    try:
        return away_until()
    except ScriptError:
        return None


def show(args):
    folder = work_folder(args.root, args.dir, args.run)
    steps = read_list(folder / REPORT)
    if not steps:
        raise ScriptError(f"no QA step recorded in {folder / REPORT}: run the QA first")
    changed = screen_changed(folder, args.screen_changed)
    page = write_page(args.root, folder, steps)
    state = read_state(folder)
    state.update({"shown_at": now_text(), "screenshots": len(steps), "page": PAGE})
    if not changed:
        state["state"] = "no-stop"
        write_state(folder, state)
        print(f"gallery: {page} - no screen changed: no stop")
        return REFUSED
    until = away_now()
    if until is not None:
        state["state"] = "no-stop"
        write_state(folder, state)
        append(folder, decision(
            f"screenshot gallery of {len(steps)} screenshots ({page})",
            "not shown, the run went on to the pull request", "away", [],
        ))
        print(f"gallery: {page} - away until {until.strftime(AWAY_FORMAT)}: no stop; "
              "logged in decisions.md for the list when back")
        return REFUSED
    state["state"] = "waiting"
    write_state(folder, state)
    print(f"gallery: {page} - a screen changed: show it to the developer and wait for one answer "
          "before the pull request")
    return OK


def answer(args):
    folder = work_folder(args.root, args.dir, args.run)
    if args.fine == (args.problem is not None):
        raise ScriptError("answer: pass --fine or --problem <what is wrong>, one of them")
    if args.problem is not None and not args.problem.strip():
        raise ScriptError("answer: --problem needs what is wrong")
    state = read_state(folder)
    if state.get("state") != "waiting":
        raise ScriptError("no gallery waits for an answer: run `qa_gallery.py show` first", REFUSED)
    text = "fine" if args.fine else one_line(args.problem)
    state.setdefault("answers", []).append({"at": now_text(), "answer": text, "problem": not args.fine})
    if args.fine:
        state["state"] = "fine"
        write_state(folder, state)
        print("gallery: fine - go on to the pull request")
        return OK
    state["state"] = "problem"
    write_state(folder, state)
    print(f"gallery: problem - start one fixer child with the developer's answer: {text}; "
          "then a QA child re-shot of the steps it touches, and `qa_gallery.py show` again")
    return PROBLEM


def ready(args):
    folder = work_folder(args.root, args.dir, args.run)
    state = read_state(folder).get("state")
    if state in ("fine", "no-stop"):
        print(f"gallery: {state} - the pull request may go on")
        return OK
    if state == "waiting":
        raise ScriptError("the gallery waits for the developer's answer", REFUSED)
    if state == "problem":
        raise ScriptError("the gallery's problem waits for its fix and re-shot, then `qa_gallery.py show`", REFUSED)
    raise ScriptError("no gallery shown yet: run `qa_gallery.py show`", REFUSED)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="qa_gallery.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("show")
    p.add_argument("--screen-changed", choices=("yes", "no"))
    add_location_args(p)
    p = sub.add_parser("answer")
    p.add_argument("--fine", action="store_true")
    p.add_argument("--problem")
    add_location_args(p)
    add_location_args(sub.add_parser("ready"))
    try:
        args = parser.parse_args(argv)
    except SystemExit as exit_:
        return BAD_INPUT if exit_.code else OK
    try:
        return {"show": show, "answer": answer, "ready": ready}[args.command](args)
    except ScriptError as error:
        print(f"qa_gallery.py: {error}", file=sys.stderr)
        return error.code
    except (OSError, ValueError) as error:
        print(f"qa_gallery.py: {error}", file=sys.stderr)
        return BAD_INPUT


if __name__ == "__main__":
    sys.exit(main())

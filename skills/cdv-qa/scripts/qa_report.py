#!/usr/bin/env python3
"""The browser QA steps of a run, one per call, and the Markdown list the final report carries.

    qa_report.py add --what <text> --expected <text> --result pass|fail --screenshot <path>
                     [--note <text>] [--root <repo>] [--dir <folder>] [--run <run profile>]
    qa_report.py render [--root <repo>] [--dir <folder>] [--run <run profile>]
    qa_report.py upload [--root <repo>] [--dir <folder>] [--run <run profile>]

The steps live in `qa-report.json` in the run's work folder. `add` refuses a step without one of
the four fields, a result other than `pass` or `fail`, or a screenshot that is not a file (paths
are relative to the root, or absolute). `render` prints one line per step in the order added.
`upload` sends the screenshot of each passed step to Notion with the cdv-notion client
(`notion upload <file>`), in step order, and prints the `**Telas:**` block of the card (also kept
as `qa-telas.md` in the work folder): one image per screenshot with the step's text as its caption,
then one line `- <file name>: envio falhou - <the failure>` per screenshot that was not uploaded.
A failed step's screenshot is not sent. An upload that fails does not fail the command.
Exit 0, 2 on a missing or bad field or when no work folder is found.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from qa_common import (  # noqa: E402
    BAD_INPUT,
    OK,
    ScriptError,
    add_location_args,
    read_list,
    required,
    work_folder,
    write_list,
)

REPORT = "qa-report.json"
FIELDS = ["what", "expected", "result", "screenshot"]
RESULTS = ("pass", "fail")
NOTION = Path(__file__).resolve().parents[2] / "cdv-notion" / "scripts" / "notion"
UPLOADED = re.compile(r"\]\((file-upload://[0-9a-fA-F-]{32,36})\)")
UPLOAD_SECONDS = 120
LABEL = "**Telas:**"
CARD_BLOCK = "qa-telas.md"


def one_line(text):
    return " ".join(str(text).split())


def add(args):
    required(args, FIELDS)
    if args.result not in RESULTS:
        raise ScriptError(f"field `result` is `{args.result}`: one of {', '.join(RESULTS)}")
    shot = Path(args.screenshot)
    if not (shot if shot.is_absolute() else Path(args.root) / shot).is_file():
        raise ScriptError(f"field `screenshot`: no file at {args.screenshot}")
    path = work_folder(args.root, args.dir, args.run) / REPORT
    steps = read_list(path)
    step = {key: one_line(getattr(args, key)) for key in FIELDS}
    if args.note:
        step["note"] = one_line(args.note)
    steps.append(step)
    write_list(path, steps)
    print(f"step {len(steps)} recorded: {step['result']} - {step['what']}")


def link(path):
    """The path as a Markdown link destination: spaces, parentheses and other unsafe characters encoded."""
    return quote(path, safe="/:@!$&'*+,;=-._~")


def render(args):
    steps = read_list(work_folder(args.root, args.dir, args.run) / REPORT)
    for number, step in enumerate(steps, start=1):
        note = f" ({step['note']})" if step.get("note") else ""
        print(
            f"{number}. {step['what']} - expected: {step['expected']} - result: **{step['result']}**{note} "
            f"![step {number}]({link(step['screenshot'])})"
        )


def caption(text):
    """The step's text as the caption of a Markdown image: what would end or break the brackets escaped."""
    return re.sub(r"([\\\[\]`<>])", r"\\\1", text)


def send(shot):
    """(the `file-upload://` address the client printed, "") or ("", why it has none)."""
    if not shot.is_file():
        return "", "no file at that path"
    if not NOTION.is_file():
        return "", "the cdv-notion client is not installed"
    try:
        proc = subprocess.run([sys.executable, str(NOTION), "upload", str(shot)], capture_output=True, text=True,
                              timeout=UPLOAD_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as error:
        return "", one_line(error)
    address = UPLOADED.search(proc.stdout)
    if proc.returncode == 0 and address:
        return address.group(1), ""
    said = [line for line in (proc.stderr or proc.stdout).splitlines() if line.strip()]
    return "", one_line(said[-1] if said else f"`notion upload` exited {proc.returncode}")[:300]


def upload(args):
    """Upload the screenshot of each passed step, in step order, and print the `**Telas:**` block of the
    card: one image per upload with the step's text as caption, then one line per screenshot that
    could not be uploaded. A failed step's screenshot is left out. A failed upload is not a failure
    of the command: the run goes on."""
    folder = work_folder(args.root, args.dir, args.run)
    images, failures = [], []
    for step in read_list(folder / REPORT):
        if step.get("result") != "pass":
            continue
        shot = Path(step["screenshot"])
        address, why = send(shot if shot.is_absolute() else Path(args.root) / shot)
        if address:
            images.append(f"![{caption(step['what'])}]({address})")
        else:
            failures.append(f"- {caption(shot.name)}: envio falhou - {caption(why)}")
    block = "\n\n".join([LABEL, *images] + (["\n".join(failures)] if failures else [])) + "\n"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / CARD_BLOCK).write_text(block, encoding="utf-8")
    sys.stdout.write(block)
    print(f"qa_report.py: {len(images)} screenshot(s) uploaded, {len(failures)} not; the block is in "
          f"{folder / CARD_BLOCK}, and an upload is placed within the hour", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="qa_report.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("add")
    for field in FIELDS:
        p.add_argument(f"--{field}")
    p.add_argument("--note")
    add_location_args(p)
    add_location_args(sub.add_parser("render"))
    add_location_args(sub.add_parser("upload"))
    args = parser.parse_args(argv)
    try:
        {"add": add, "render": render, "upload": upload}[args.command](args)
    except ScriptError as error:
        print(f"qa_report.py: {error}", file=sys.stderr)
        return error.code
    return OK


if __name__ == "__main__":
    sys.exit(main())

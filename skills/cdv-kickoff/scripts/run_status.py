#!/usr/bin/env python3
"""Keep the status of a kickoff run: one line per stage of the run profile's chain.

    run_status.py [--root <repo>] [--run <run profile>] start <stage> [--child <name>] [--waiting <what>] [--line <text>]
    run_status.py [--root <repo>] [--run <run profile>] done <stage> [--child <name>] [--waiting <what>] [--line <text>]
    run_status.py [--root <repo>] [--run <run profile>] retry <stage> [--child <name>] [--waiting <what>] [--line <text>]
    run_status.py [--root <repo>] [--run <run profile>] show

`--root` and `--run` may also follow the subcommand (`run_status.py show --run <file>`).
`start` opens a stage once every stage before it in the chain is `done`, `skipped` or `capped`, and
refuses (exit 3, nothing changed) any other. After `build`, `verify` (the tlc review) and `review`
(the code review) may run at the same time; `fix` starts only when both are over, and is skipped
only when both are. `verify` may start again after it is done, while no stage after it but `review`
has started, until the run profile's `verify_rounds` rounds are recorded: the start after that exits
3 and marks it `capped`. A stage whose run profile value is `none` or `0` is `skipped` and never
starts. `retry` hands a `running` stage whose child died to a new child, at most twice per stage; on
a stage in any other state it exits 3 with nothing changed, so it never reopens a `done` stage nor
adds a Verifier round. `show` prints, per stage: name, state (`pending`, `running`, `done`,
`skipped`, `capped`), start and end time (UTC), the child that ran it, its role.

The status is `status.json` in the feature's work folder, beside `run.yaml` (or in `RUN-<slug>/`
for a `RUN-<slug>.yaml` at the root). Every command that changes a stage also rewrites the machine's
status page (door 3): `runs.json` and `runs.html` in `$XDG_STATE_HOME/cdv-harness/` (default
`~/.local/state/cdv-harness/`), one row per run of every repository, with its stage, child, since,
what it waits on the developer for (`--waiting`, empty when nothing) and its last line (`--line`,
default the command's own line). A run whose merge or deploy ended without its card moment
(`after_pr.py run` exited `4`) shows `waiting: card` until the card holds it, and one that went on
without it (`--card-skip`) shows `waiting: card skipped (<moment>)` until it does. A run whose chain is
complete keeps its row with `stage: done`.
Writers take a lock and replace the files whole, so two runs writing at once both keep their row.
Exit 0 ok, 2 an unknown stage or no valid run profile, 3 refused.
"""

import argparse
import html
import json
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True  # nothing written beside the vendored scripts
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_common import (  # noqa: E402
    BAD_INPUT,
    OK,
    PARALLEL_STAGES,
    REFUSED,
    ScriptError,
    card_owed,
    card_skipped,
    find_run_profile,
    load_run_profile,
    repo_profile,
    run_folder,
    setting,
    stage_role,
    stage_skipped,
    state_dir,
)

try:  # POSIX; elsewhere the page is still replaced whole, without the lock
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

MAX_RETRIES = 2
STATES = ("pending", "running", "done", "skipped", "capped")
OVER = ("done", "skipped", "capped")
PAGE_FIELDS = ("repo", "feature", "stage", "child", "since", "waiting", "last_line", "updated")


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def one_line(text):
    return " ".join(str(text or "").split())


# -- the status page (door 3) ----------------------------------------------------------------


@contextmanager
def page_lock(folder):
    with open(folder / "runs.lock", "a+", encoding="utf-8") as handle:
        if fcntl:
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl:
                fcntl.flock(handle, fcntl.LOCK_UN)


def replace_whole(path, text):
    """Write beside the file, then rename over it: a reader sees the old file or the new one."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_rows(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    runs = data.get("runs") if isinstance(data, dict) else None
    return [row for row in runs if isinstance(row, dict)] if isinstance(runs, list) else []


def render_page(rows):
    head = ["Repository", "Feature", "Stage", "Child", "Since", "Waits on you for", "Last line", "Updated"]
    body = []
    for row in rows:
        cells = [html.escape(str(row.get(field, ""))) for field in PAGE_FIELDS]
        mark = ' class="waiting"' if row.get("waiting") else ""
        body.append(f"<tr{mark}>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    return (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta http-equiv=\"refresh\" content=\"30\">\n<title>Harness runs</title>\n<style>\n"
        "body{font:14px system-ui,sans-serif;margin:16px;background:#fff;color:#111}\n"
        "table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #ddd;padding:6px;text-align:left}\n"
        "tr.waiting td{background:#fff4cc}\n"
        "@media (prefers-color-scheme: dark){body{background:#111;color:#eee}tr.waiting td{background:#4a3b00}}\n"
        "</style>\n</head>\n<body>\n<h1>Harness runs</h1>\n<table>\n<tr>"
        + "".join(f"<th>{name}</th>" for name in head)
        + "</tr>\n"
        + "\n".join(body)
        + "\n</table>\n</body>\n</html>\n"
    )


def write_page(row):
    folder = state_dir()
    folder.mkdir(parents=True, exist_ok=True)
    with page_lock(folder):
        page = folder / "runs.json"
        rows = [r for r in read_rows(page) if (r.get("repo"), r.get("feature")) != (row["repo"], row["feature"])]
        rows.append(row)
        rows.sort(key=lambda r: str(r.get("updated", "")), reverse=True)
        replace_whole(page, json.dumps({"runs": rows}, indent=2) + "\n")
        replace_whole(folder / "runs.html", render_page(rows))


class Run:
    def __init__(self, root, explicit, waiting="", line=""):
        self.root = Path(root)
        self.profile_path = find_run_profile(self.root, explicit)
        self.profile = load_run_profile(self.profile_path)
        self.chain = list(self.profile["chain"])
        self.path = run_folder(self.root, self.profile_path) / "status.json"
        self.waiting = one_line(waiting)
        self.line = one_line(line)
        self.stages = {}
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except ValueError as error:
                raise ScriptError(f"{self.path}: not JSON ({error})") from error
            self.stages = data.get("stages", {}) if isinstance(data, dict) else {}

    def record(self, stage):
        return self.stages.setdefault(stage, {"state": "pending", "rounds": 0, "retries": 0})

    def state(self, stage):
        stored = self.stages.get(stage, {}).get("state")
        if stored and stored != "pending":
            return stored
        return "skipped" if stage_skipped(stage, self.profile) else "pending"

    def check_stage(self, stage):
        if stage not in self.chain:
            raise ScriptError(f"unknown stage `{stage}`: the chain of {self.profile_path.name} is {', '.join(self.chain)}")

    def together(self, stage):
        """The stages that may run beside `stage`, itself included."""
        return PARALLEL_STAGES if stage in PARALLEL_STAGES else (stage,)

    def blocking(self, stage):
        """The first stage before `stage` in the chain that is not over and may not run beside it."""
        for earlier in self.chain[: self.chain.index(stage)]:
            if earlier not in self.together(stage) and self.state(earlier) not in OVER:
                return earlier
        return None

    def next_pending(self):
        for stage in self.chain:
            if self.state(stage) in ("pending", "running"):
                return stage
        return None

    def save(self, message):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"run_profile": str(self.profile_path), "stages": self.stages}
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)
        self.refresh(message)

    def refresh(self, message):
        """Rewrite the run's row of the status page; no stage changes (the after-PR path calls it)."""
        try:
            write_page(self.page_row(message))
        except OSError as error:  # the page is a view of status.json: never a reason to stop the run
            print(f"run_status: status page not written ({error})", file=sys.stderr)

    def skipped(self):
        moments = card_skipped(self.path.parent)
        return f"card skipped ({', '.join(moments)})" if moments else ""

    def page_row(self, message):
        running = [s for s in self.chain if self.state(s) == "running"]
        if running:
            stage = "+".join(running)
            since = min(self.stages[s].get("start") or now() for s in running)
        else:
            nxt = self.next_pending()
            stage = f"next: {nxt}" if nxt else "done"
            ends = [r.get("end") for r in self.stages.values() if isinstance(r, dict) and r.get("end")]
            since = max(ends) if ends else now()
        return {
            "repo": setting(repo_profile(self.root), "repo_name") or self.root.resolve().name,
            "feature": self.profile["feature"],
            "stage": stage,
            "child": "+".join(self.stages[s].get("child") or "-" for s in running) if running else "",
            "since": since,
            # a merge or a deploy whose card moment is not written yet shows as `waiting: card`
            # and one the run went on without (`--card-skip`) as `card skipped (<moment>)` until it is
            "waiting": self.waiting or ("card" if card_owed(self.path.parent) else "") or self.skipped(),
            "last_line": self.line or message,
            "updated": now(),
        }

    # -- commands --------------------------------------------------------------------------

    def start(self, stage, child):
        self.check_stage(stage)
        state = self.state(stage)
        if state == "skipped":
            raise ScriptError(f"`{stage}` is skipped by the run profile and never starts", REFUSED)
        if state == "capped":
            raise ScriptError(f"`{stage}` is capped; go on to the next stage", REFUSED)
        if state == "running":
            raise ScriptError(f"`{stage}` is already running", REFUSED)
        running = [s for s in self.chain if self.state(s) == "running" and s not in self.together(stage)]
        if running:
            raise ScriptError(f"`{running[0]}` is still running: mark it done first", REFUSED)
        if stage == "verify" and state == "done":
            later = [s for s in self.chain[self.chain.index(stage) + 1 :] if s not in self.together(stage)]
            if any(self.state(s) not in ("pending", "skipped") for s in later):
                raise ScriptError("`verify` cannot start again once a later stage has started", REFUSED)
        elif state == "done":
            raise ScriptError(f"`{stage}` is done (next: {self.next_pending() or 'none'})", REFUSED)
        elif self.blocking(stage):
            raise ScriptError(f"`{stage}` waits for `{self.blocking(stage)}` (next: {self.next_pending()})", REFUSED)
        record = self.record(stage)
        if stage == "verify":
            cap = int(self.profile["verify_rounds"])
            if record.get("rounds", 0) >= cap:
                record["state"] = "capped"
                record["end"] = record.get("end") or now()
                message = (
                    f"`verify` capped after {cap} round(s): write each open item, tagged `defect` or `proof-gap`, "
                    "into the pull request description and go on to the next stage"
                )
                self.save(f"run_status: {message}")
                raise ScriptError(message, REFUSED)
            record["rounds"] = record.get("rounds", 0) + 1
        record.update({"state": "running", "start": now(), "end": None})
        if child:
            record["child"] = child
        extra = f" (round {record['rounds']} of {self.profile['verify_rounds']})" if stage == "verify" else ""
        message = f"run_status: {stage} running{extra}"
        self.save(message)
        print(message)

    def done(self, stage, child):
        self.check_stage(stage)
        if self.state(stage) != "running":
            raise ScriptError(f"`{stage}` is {self.state(stage)}, not running", REFUSED)
        record = self.record(stage)
        record.update({"state": "done", "end": now()})
        if child:
            record["child"] = child
        nxt = self.next_pending()
        message = f"run_status: {stage} done; next: {nxt or 'none - the chain is complete'}"
        self.save(message)
        print(message)

    def retry(self, stage, child):
        self.check_stage(stage)
        state = self.state(stage)
        if state != "running":
            raise ScriptError(
                f"`{stage}` is {state}: only a running stage (its child died) can be retried", REFUSED
            )
        record = self.record(stage)
        if record.get("retries", 0) >= MAX_RETRIES:
            raise ScriptError(f"`{stage}` was retried {MAX_RETRIES} times already: the stage itself is in question, put it to the developer", REFUSED)
        record["retries"] = record.get("retries", 0) + 1
        record.update({"state": "running", "start": now(), "end": None})
        if child:
            record["child"] = child
        message = f"run_status: {stage} running again (retry {record['retries']} of {MAX_RETRIES})"
        self.save(message)
        print(message)

    def show(self):
        for stage in self.chain:
            record = self.stages.get(stage, {})
            fields = [
                stage,
                self.state(stage),
                record.get("start") or "-",
                record.get("end") or "-",
                record.get("child") or "-",
                f"role={stage_role(stage, self.profile) or '-'}",
            ]
            if stage == "verify":
                fields.append(f"rounds={record.get('rounds', 0)}/{self.profile['verify_rounds']}")
            if record.get("retries"):
                fields.append(f"retries={record['retries']}/{MAX_RETRIES}")
            print(" ".join(fields))


def add_location(parser, suppress=False):
    """`--root` and `--run`, before the subcommand or after it. After it they default to nothing,
    so a value given before the subcommand is kept."""
    root_default = argparse.SUPPRESS if suppress else "."
    run_default = argparse.SUPPRESS if suppress else None
    parser.add_argument("--root", default=root_default, help="repository root (default: the current directory)")
    parser.add_argument("--run", default=run_default, help="the run profile file (default: the only one under the root)")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_location(parser)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "done", "retry"):
        p = sub.add_parser(name)
        p.add_argument("stage")
        p.add_argument("--child", help="the child that runs the stage (thread, task or agent id)")
        p.add_argument("--waiting", default="", help="what the run now waits on the developer for (status page)")
        p.add_argument("--line", default="", help="the orchestrator's status line (status page)")
        add_location(p, suppress=True)
    add_location(sub.add_parser("show"), suppress=True)
    args = parser.parse_args(argv)
    if getattr(args, "child", None) and any(c.isspace() for c in args.child):
        print("run_status: --child takes one word", file=sys.stderr)
        return BAD_INPUT
    try:
        run = Run(args.root, args.run, getattr(args, "waiting", ""), getattr(args, "line", ""))
        if args.command == "start":
            run.start(args.stage, args.child)
        elif args.command == "done":
            run.done(args.stage, args.child)
        elif args.command == "retry":
            run.retry(args.stage, args.child)
        else:
            run.show()
    except ScriptError as error:
        print(f"run_status: {error}", file=sys.stderr)
        return error.code
    return OK


if __name__ == "__main__":
    sys.exit(main())

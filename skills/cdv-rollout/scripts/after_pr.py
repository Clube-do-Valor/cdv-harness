#!/usr/bin/env python3
"""Run the after-PR answer of a kickoff run, and give the next version tag.

    after_pr.py run --pr <N> --branch <branch> [--run <run profile>] [--root <repo>]
                    [--strategy merge_commit|squash|fast_forward] [--timeout <s>] [--interval <s>]
                    [--card <key or url>|none] [--card-skip <reason>]
    after_pr.py next-tag [--ref <commit>] [--pattern <shape>] [--bump <kind>] [--root <repo>]

`run` reads `after_pr` of the run profile (absent, or a plan a judge approved: `stop`) and the
repository profile (`pr_cli`, `default_branch`, `rollout_tag_pattern`, `rollout_tag_bump`):

- `stop`: nothing is called; the run ends at the open pull request.
- `merge-when-green`: wait for the pipeline (`cdv-finalize/scripts/watch_pipeline.py`), merge
  (`<pr_cli> pr merge <N>`, or `gh pr merge <N>`), stop.
- `merge-and-deploy`: wait, merge, push the annotated version tag of `rollout_tag_pattern` and
  `rollout_tag_bump` on the merge commit, then hand over to the production steps of `cdv-rollout`.
  With no `rollout_tag_pattern` the run stops at the merge and says so. Under `conventional`, a
  range with a breaking change (a major bump) also stops at the merge, no tag pushed: a major is
  the developer's decision.

The card. Where `ticket_system` is `notion`, the run names its card with `--card` on the first call
(`--card none` when the pull request was opened without one). A merge owes the card its merged
moment and a pushed tag its deployed moment, both written by `cdv-notion-ticket`: the call that
merges, and the call that pushes the tag, print that moment as their `next:` line and exit 4, and
every later call exits 4 at the same place until `card_contract.py check <card> --moment <moment>
--after <the time of that event>` exits 0: the card is at that status and was edited after the
merge or the tag (Notion keeps the edit time to the minute, so a write in the same minute as the
event does not count). Then the run goes on: after the merged moment to the tag, after the deployed one to the
production steps. What was done is kept in `after-pr.json` of the run's work folder, so a later call
neither waits for the pipeline nor merges nor tags again, and the status page shows the run as
`waiting: card` while a moment is owed. `--card-skip <reason>` goes on without the moment that is
owed, for the one case the card cannot hold it yet (its status waits for a pull request of another
repository, or Notion cannot be reached); the reason is printed and kept, the status page shows the
run as `waiting: card skipped (<moment>)`, and every later call checks the card again and prints
`card: skipped - ...` before its `next:` line, until the check passes for that moment.

The last line printed is always `next: ...`: where the run goes from here.
Exit 0 done (the `next:` line says what follows), 1 the pipeline is red, the merge or the tag was
refused (nothing after that step ran), 2 bad input (no run profile, no `pr_cli`, a pattern with no
`X.Y.Z`, an unknown bump, no tag of the pattern to start from, no `--card` where the repository
keeps cards), 3 the pipeline did not end before `--timeout` (nothing merged: run it again), 4 the
card owes the moment of the merge or of the deploy (nothing after that event ran: write it, then
run it again).

`next-tag` prints the tag that would follow the last tag of the pattern reachable from `--ref`
(default `HEAD`): `conventional` bumps the major on a breaking change (`type!:` or `BREAKING
CHANGE`), the minor on a `feat`, the patch otherwise; `patch`, `minor` and `major` always bump that
number. The pattern and the bump default to the repository profile's. `next-tag` only prints:
the stop at a major bump belongs to `run`.
"""

import argparse
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
SKILLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SKILLS / "cdv-kickoff" / "scripts"))

from run_common import (  # noqa: E402
    AFTER_PR_FILE,
    AFTER_PR_STOP,
    CARD_MOMENTS,
    BAD_INPUT,
    OK,
    ScriptError,
    after_pr_state,
    find_run_profile,
    load_run_profile,
    repo_profile,
    run_folder,
    setting,
)
from run_status import Run  # noqa: E402

WATCH = SKILLS / "cdv-finalize" / "scripts" / "watch_pipeline.py"
CARD_CHECK = SKILLS / "cdv-notion-ticket" / "scripts" / "card_contract.py"
FAILED, NOT_YET, CARD_OWED = 1, 3, 4
NUMBERS = "X.Y.Z"
BUMPS = ("conventional", "patch", "minor", "major")
STRATEGIES = ("merge_commit", "squash", "fast_forward")
GH_STRATEGY = {"merge_commit": "--merge", "squash": "--squash", "fast_forward": "--rebase"}
BREAKING_RE = re.compile(r"^[A-Za-z]+(\([^)]*\))?!:")
FEAT_RE = re.compile(r"^feat(\([^)]*\))?:")


class StepFailed(Exception):
    """A step refused: the message is the `next:` line's reason."""


def say(line):
    print(line, flush=True)


def git(root, *args):
    proc = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True)
    if proc.returncode != 0:
        raise StepFailed(f"`git {' '.join(args)}` exited {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:300]}")
    return proc.stdout.strip()


# -- the tag ----------------------------------------------------------------------------------


def tag_shape(pattern):
    """(regex of the pattern's tags, prefix, suffix); ScriptError(2) when it holds no X.Y.Z."""
    if pattern.count(NUMBERS) != 1 or re.search(r"\s", pattern):
        raise ScriptError(f"rollout_tag_pattern must hold `{NUMBERS}` once and no space (`vX.Y.Z`, `X.Y.Z`), got {pattern!r}")
    prefix, suffix = pattern.split(NUMBERS)
    regex = re.compile("^" + re.escape(prefix) + r"(\d+)\.(\d+)\.(\d+)" + re.escape(suffix) + "$")
    return regex, prefix, suffix


def check_bump(bump):
    if bump not in BUMPS:
        raise ScriptError(f"rollout_tag_bump must be one of {', '.join(BUMPS)}, got {bump!r}")
    return bump


def bump_of(root, last, ref, bump):
    if bump != "conventional":
        return bump
    log = git(root, "log", "--format=%s%x1f%b%x1e", f"{last}..{ref}")
    commits = [entry.strip().split("\x1f", 1) for entry in log.split("\x1e") if entry.strip()]
    if not commits:
        raise ScriptError(f"nothing new between {last} and {ref}: no tag to push")
    kind = "patch"
    for subject, *body in commits:
        text = body[0] if body else ""
        if BREAKING_RE.match(subject) or re.search(r"^BREAKING[ -]CHANGE:", text, re.M):
            return "major"
        if FEAT_RE.match(subject):
            kind = "minor"
    return kind


def next_tag(root, ref, pattern, bump):
    return next_tag_and_kind(root, ref, pattern, bump)[0]


def next_tag_and_kind(root, ref, pattern, bump):
    """(the next tag, the bump it makes: `major`, `minor` or `patch`)."""
    regex, prefix, suffix = tag_shape(pattern)
    check_bump(bump)
    try:
        merged = git(root, "tag", "--merged", ref, "--list").split()
    except StepFailed as exc:
        raise ScriptError(str(exc)) from exc
    versions = [(tuple(int(n) for n in m.groups()), tag) for tag in merged for m in [regex.match(tag)] if m]
    if not versions:
        raise ScriptError(f"no tag of the shape {pattern} reaches {ref}: push the first one by hand")
    (major, minor, patch), last = max(versions)
    kind = bump_of(root, last, ref, bump)
    if kind == "major":
        numbers = (major + 1, 0, 0)
    elif kind == "minor":
        numbers = (major, minor + 1, 0)
    else:
        numbers = (major, minor, patch + 1)
    return prefix + ".".join(str(n) for n in numbers) + suffix, kind


def cmd_next_tag(args):
    root = Path(args.root).resolve()
    profile = repo_profile(root)
    pattern = args.pattern or setting(profile, "rollout_tag_pattern")
    if not pattern:
        raise ScriptError("no rollout_tag_pattern in the repository profile and no --pattern")
    say(next_tag(root, args.ref, pattern, args.bump or setting(profile, "rollout_tag_bump") or "conventional"))
    return OK


# -- the after-PR answer ----------------------------------------------------------------------


def client_argv(root, value):
    argv = shlex.split(value)
    first = Path(argv[0])
    if not first.is_absolute() and len(first.parts) > 1 and (Path(root) / first).exists():
        argv[0] = str(Path(root) / first)
    return argv


def call(argv, root, what):
    try:
        proc = subprocess.run(argv, cwd=str(root), capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise StepFailed(f"{what}: {exc}") from exc
    if proc.returncode != 0:
        raise StepFailed(f"{what}: `{' '.join(argv)}` exited {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:300]}")
    return proc.stdout.strip()


def wait_for_pipeline(root, args):
    """0 green, 1 red, 2 no client, 3 not ended: the exit of watch_pipeline.py, its lines relayed."""
    argv = [sys.executable, str(WATCH), "--root", str(root), "--branch", args.branch,
            "--timeout", str(args.timeout), "--interval", str(args.interval)]
    proc = subprocess.run(argv, cwd=str(root), capture_output=True, text=True)
    for line in proc.stdout.splitlines():
        say(f"pipeline: {line}")
    if proc.stderr.strip():
        print(proc.stderr.strip(), file=sys.stderr)
    return proc.returncode


def merge(root, cli, args):
    argv = client_argv(root, cli)
    number = str(args.pr)
    if Path(argv[0]).name == "gh":
        call(argv + ["pr", "merge", number, GH_STRATEGY[args.strategy or "merge_commit"]], root, "the merge was refused")
        return call(argv + ["pr", "view", number, "--json", "mergeCommit", "--jq", ".mergeCommit.oid"], root,
                    "the merge commit could not be read")
    strategy = ["--strategy", args.strategy] if args.strategy else []
    out = call(argv + ["pr", "merge", number, *strategy], root, "the merge was refused")
    return out.split()[-1] if out else ""


# -- the card on the merge path ---------------------------------------------------------------


class MergePath:
    """What this run's after-PR path has done (`after-pr.json` of the work folder) and the card it
    owes a moment to. `card` is "" when the repository keeps no Notion card or the run has none."""

    def __init__(self, root, run_path, profile, args):
        self.root, self.run_path, self.args = root, run_path, args
        self.folder = run_folder(root, run_path)
        self.state = after_pr_state(self.folder)
        if self.state.get("pr") != args.pr:
            self.state = {"pr": args.pr}  # another pull request: nothing of this one is done yet
        self.card = ""
        if setting(profile, "ticket_system") == "notion":
            named = (args.card or self.state.get("card") or "").strip()
            if not named:
                raise ScriptError("`ticket_system` is notion and the run names no card: pass `--card <key or url>`, "
                                  "or `--card none` when the pull request was opened without a card; nothing was merged")
            self.state["card"] = named
            self.card = "" if named.lower() == "none" else named

    def save(self, line=None):
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / AFTER_PR_FILE
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(self.state, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        if line:  # the row of the status page: `waiting: card` while a moment is owed
            try:
                Run(self.root, str(self.run_path), line=line).refresh(line)
            except ScriptError as error:  # the page is a view: never a reason to stop the run
                print(f"after_pr.py: status page not written ({error})", file=sys.stderr)

    def owe(self, moment, event):
        """The event just happened: with a card, its moment is owed (True) and is the `next:` line."""
        if not self.card:
            self.save()
            return False
        self.state["owed"] = moment
        self.state["owed_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.state["event"] = event
        self.save(self.next_line())
        say(self.next_line())
        return True

    def next_line(self):
        moment = self.state["owed"]
        return (f"next: card - {self.state.get('event', '')}: run the merged or deployed moment of cdv-notion-ticket "
                f"({moment}) on {self.card}, then run `after_pr.py run` again; it exits 4 until "
                f"`card_contract.py check {self.card} --moment {moment}{self.after_flag()}` exits 0")

    def after_flag(self):
        """` --after <time>` of the event the owed moment follows; empty for a file an older script left."""
        return f" --after {self.state['owed_at']}" if self.state.get("owed_at") else ""

    def card_holds(self):
        """False while the card owes the moment of the last event: the check's lines, then the `next:` line."""
        moment = self.state.get("owed")
        if not self.card:
            return True
        if not moment:
            self.remind_skipped()
            return True
        self.remind_skipped(but=moment)  # an earlier moment the run went on without
        reason = " ".join((self.args.card_skip or "").split())
        if reason:
            self.state.setdefault("skipped", {})[moment] = reason
            self.state.setdefault("skipped_at", {})[moment] = self.state.get("owed_at") or ""
            done = f"card: the {moment} moment of {self.card} is left unwritten: {reason}"
        else:
            code, lines = card_check(self.root, self.card, moment, self.state.get("owed_at"))
            if code != OK:
                for line in lines:
                    say(f"card: {line}")
                say(self.next_line())
                return False
            self.state.setdefault("written", []).append(moment)
            done = f"card: {self.card} holds the {moment} moment"
        self.state["owed"] = ""
        self.save(done)
        say(done)
        return True

    def remind_skipped(self, but=None):
        """A moment the run went on without (`--card-skip`) is said again on every later call, before
        its `next:` line, until the card's check passes for it; the status page shows it until then."""
        skipped = self.state.get("skipped") if isinstance(self.state.get("skipped"), dict) else {}
        written = self.state.setdefault("written", [])
        for moment in CARD_MOMENTS:
            if moment == but or moment not in skipped or moment in written:
                continue
            code, _lines = card_check(self.root, self.card, moment, (self.state.get("skipped_at") or {}).get(moment))
            if code == OK:
                written.append(moment)
                line = f"card: {self.card} now holds the {moment} moment that was skipped"
                self.save(line)
            else:
                line = f"card: skipped - the {moment} moment of {self.card} is still unwritten: {skipped[moment]}"
            say(line)


def card_check(root, card, moment, after=None):
    """(exit code, lines) of `card_contract.py check <card> --moment <moment> --after <the time the
    moment became owed>`; a check that cannot run is not a clean card."""
    argv = [sys.executable, str(CARD_CHECK), "check", card, "--moment", moment]
    if after:
        argv += ["--after", after]
    try:
        proc = subprocess.run(argv, cwd=str(root), capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return FAILED, [f"the check did not run: {exc}"]
    return proc.returncode, [line for line in (proc.stdout + proc.stderr).splitlines() if line.strip()]


def cmd_run(args):
    root = Path(args.root).resolve()
    run_path = find_run_profile(root, args.run)
    run = load_run_profile(run_path)
    after = run.get("after_pr") or AFTER_PR_STOP
    if run.get("approved_by") == "judge":
        after = AFTER_PR_STOP  # a plan a judge approved is built up to the open pull request only
    if after == AFTER_PR_STOP:
        say(f"next: stop - after_pr is stop: the run ends at the open pull request #{args.pr}; "
            "a merge or a deploy waits for the developer's word")
        return OK

    profile = repo_profile(root)
    cli = setting(profile, "pr_cli")
    if not cli:
        raise ScriptError("`pr_cli` is not set in the repository profile: no client to merge with")
    default = setting(profile, "default_branch") or "main"
    pattern = setting(profile, "rollout_tag_pattern")
    bump = setting(profile, "rollout_tag_bump") or "conventional"
    if after == "merge-and-deploy" and pattern:
        tag_shape(pattern)  # a bad pattern or bump stops the run before anything is merged
        check_bump(bump)
    path = MergePath(root, run_path, profile, args)  # no card named where one is kept stops the run here
    state = path.state

    if not state.get("merged"):
        # 1. Wait for the pipeline.
        code = wait_for_pipeline(root, args)
        if code == FAILED:
            say("next: stop - the pipeline is red: fix it in the same pull request; nothing was merged")
            return FAILED
        if code == NOT_YET:
            say("next: wait - the pipeline has not ended: run `after_pr.py run` again; nothing was merged")
            return NOT_YET
        if code != OK:
            raise ScriptError("the pipeline could not be read (watch_pipeline.py exited "
                              f"{code}); nothing was merged")

        # 2. Merge.
        try:
            commit = merge(root, cli, args)
        except StepFailed as exc:
            say(f"next: stop - {exc}; nothing was merged")
            return FAILED
        say(f"merged #{args.pr}: {commit or '(commit not printed)'}")
        state.update(merged=True, commit=commit)
        if path.owe("merged", f"#{args.pr} is merged"):
            return CARD_OWED
    else:
        commit = state.get("commit") or ""
        say(f"merged #{args.pr} in an earlier call: {commit or '(commit not printed)'}")
    if not path.card_holds():
        return CARD_OWED
    if state.get("tag"):
        say(f"tagged {state['tag']} in an earlier call")
        return production_steps()
    if after == "merge-when-green":
        say(f"next: stop - merged #{args.pr} on after_pr: merge-when-green; the run ends here")
        return OK
    if not pattern:
        say("next: stop at the merge - rollout_tag_pattern is not set in the repository profile: "
            "no tag is pushed and no production step runs; the tag and the deploy are the developer's")
        return OK

    # 3. Push the version tag on the merge commit.
    try:
        git(root, "fetch", "-q", "origin", default, "--tags")
        target = commit if commit and subprocess.run(
            ["git", "cat-file", "-e", f"{commit}^{{commit}}"], cwd=str(root), capture_output=True
        ).returncode == 0 else f"origin/{default}"
        target = git(root, "rev-parse", f"{target}^{{commit}}")
        tag, kind = next_tag_and_kind(root, target, pattern, bump)
        if bump == "conventional" and kind == "major":
            # A major bump is the developer's decision, never an unattended push (the plan fixes
            # minor on a `feat` and patch otherwise); `rollout_tag_bump: major` is his own choice.
            say(f"next: stop at the merge - a breaking change makes this a major bump ({tag}), which is the "
                "developer's decision: no tag was pushed and no production step runs; ask the developer, then push the tag by hand")
            return OK
        git(root, "tag", "-a", tag, "-m", f"release {tag}", target)
        git(root, "push", "-q", "origin", f"refs/tags/{tag}")
    except (StepFailed, ScriptError) as exc:
        say(f"next: stop at the merge - the tag was not pushed: {exc}")
        return FAILED
    say(f"tagged {tag} at {target[:12]} and pushed it")
    state["tag"] = tag
    if path.owe("deployed", f"{tag} is pushed; when the deploy it starts has ended"):
        return CARD_OWED
    return production_steps()


def production_steps():
    # 4. The production steps.
    say("next: the production steps of cdv-rollout (Step 2), one per question; with the developer away, "
        "stop at the first")
    return OK


def main(argv=None):
    parser = argparse.ArgumentParser(prog="after_pr.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run", help="wait for the pipeline, merge, tag, as after_pr says")
    p.add_argument("--pr", required=True, type=int)
    p.add_argument("--branch", required=True)
    p.add_argument("--run", help="the run profile (default: the only one under the root)")
    p.add_argument("--root", default=".")
    p.add_argument("--strategy", choices=STRATEGIES)
    p.add_argument("--timeout", type=float, default=1800.0, help="seconds to wait for the pipeline (default 1800)")
    p.add_argument("--interval", type=float, default=30.0, help="seconds between two reads (default 30)")
    p.add_argument("--card", help="the run's card (a key or a url), or `none`; kept for the later calls")
    p.add_argument("--card-skip", metavar="REASON", help="go on without the card moment that is owed, for this reason")
    p.set_defaults(func=cmd_run)
    p = sub.add_parser("next-tag", help="the tag that follows the last one of the pattern")
    p.add_argument("--ref", default="HEAD")
    p.add_argument("--pattern")
    p.add_argument("--bump")
    p.add_argument("--root", default=".")
    p.set_defaults(func=cmd_next_tag)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ScriptError as exc:
        print(f"after_pr.py: {exc}", file=sys.stderr)
        return exc.code if exc.code else BAD_INPUT


if __name__ == "__main__":
    sys.exit(main())

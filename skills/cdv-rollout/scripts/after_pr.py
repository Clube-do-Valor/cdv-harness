#!/usr/bin/env python3
"""Run the after-PR answer of a kickoff run, and give the next version tag.

    after_pr.py run --pr <N> --branch <branch> [--run <run profile>] [--root <repo>]
                    [--strategy merge_commit|squash|fast_forward] [--timeout <s>] [--interval <s>]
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

The last line printed is always `next: ...`: where the run goes from here.
Exit 0 done (the `next:` line says what follows), 1 the pipeline is red, the merge or the tag was
refused (nothing after that step ran), 2 bad input (no run profile, no `pr_cli`, a pattern with no
`X.Y.Z`, an unknown bump, no tag of the pattern to start from), 3 the pipeline did not end before
`--timeout` (nothing merged: run it again).

`next-tag` prints the tag that would follow the last tag of the pattern reachable from `--ref`
(default `HEAD`): `conventional` bumps the major on a breaking change (`type!:` or `BREAKING
CHANGE`), the minor on a `feat`, the patch otherwise; `patch`, `minor` and `major` always bump that
number. The pattern and the bump default to the repository profile's. `next-tag` only prints:
the stop at a major bump belongs to `run`.
"""

import argparse
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
SKILLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SKILLS / "cdv-kickoff" / "scripts"))

from run_common import (  # noqa: E402
    AFTER_PR_STOP,
    BAD_INPUT,
    OK,
    ScriptError,
    find_run_profile,
    load_run_profile,
    repo_profile,
    setting,
)

WATCH = SKILLS / "cdv-finalize" / "scripts" / "watch_pipeline.py"
FAILED, NOT_YET = 1, 3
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


def cmd_run(args):
    root = Path(args.root).resolve()
    run = load_run_profile(find_run_profile(root, args.run))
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

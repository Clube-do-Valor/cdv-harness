#!/usr/bin/env python3
"""Render the brief a child of a kickoff run starts from, and write the run's standing orders.

    brief.py [--root <repo>] [--run <run profile>] render <role> [--root <repo>] [--run <run profile>]
    brief.py [--root <repo>] [--run <run profile>] orders [--root <repo>] [--run <run profile>]

`render` prints the brief: what a child on any account needs and cannot inherit - the run profile
path, the worktree the child works in (the root the brief is rendered for, as an absolute path), the standing orders of the work folder, the role, the skill to load, the vendored references,
the gates of the repository profile (only the tests of the touched files before a commit), the
handoff rule, where a side finding goes, and the unattended rule. The orchestrator's brief also
holds the restart rule and the `--card` it passes to `after_pr.py run`. The orchestrator adds the
task of the stage below it.
`orders` writes `standing-orders.md` (the core template, `references/standing-orders.md` of this
skill) and the `handoffs/` folder into the run's work folder; a `standing-orders.md` already there
is kept, since it holds the rules the developer added during the run.
Exit 0, 2 when there is no valid run profile or the role is unknown.
"""

import argparse
import re
import shutil
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # nothing written beside the vendored scripts
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_common import (  # noqa: E402
    BAD_INPUT,
    OK,
    ROLES,
    ScriptError,
    find_run_profile,
    load_run_profile,
    repo_profile,
    run_folder,
    setting,
)

TEMPLATE = Path(__file__).resolve().parent.parent / "references" / "standing-orders.md"
ORDERS = "standing-orders.md"
HANDOFFS = "handoffs"
FINDINGS = "findings.md"

# Role -> (skill to load, what to do with it).
ROLE_SKILL = {
    "orchestrator": ("cdv-kickoff", "run the chain of the run profile"),
    "builder": ("tlc-spec-lean", "Build phase (references/build.md): slice by slice, each with its tests, one commit per slice"),
    "builder_risk": ("tlc-spec-lean", "Build phase (references/build.md): slice by slice, each with its tests, one commit per slice"),
    "verifier": ("tlc-spec-lean", "Review phase (references/review.md): the one tlc review, on the same commit as the code review; you are not the author"),
    "reviewer": ("cdv-code-review", "bugs and regressions only: no refactor, no style"),
    "fixer": ("cdv-apply-review", "one commit per finding, on the same branch"),
    "qa": ("cdv-qa", "drive the browser yourself and record every step"),
    "research": ("cdv-research-round", "one research round into the feature's work folder"),
    "judge": ("cdv-kickoff", "the blind-judges recipe: .claude/skills/cdv-kickoff/references/optional/blind-judges.md"),
}

# Gate commands of the repository profile, by what they run on before a commit.
TEST_GATES = ["cmd_test_backend_filter", "cmd_test_backend", "cmd_test_frontend"]
CHANGED_FILE_GATES = ["cmd_format_backend", "cmd_static_analysis", "cmd_format_frontend", "cmd_lint_frontend"]
BUILD_GATES = ["cmd_build_frontend"]
GATE_KEYS = TEST_GATES + CHANGED_FILE_GATES + BUILD_GATES

GATE_RULE = (
    "Gates before a commit: only the tests of the files you touched, plus the formatter and static "
    "analysis on the changed files; the full suite runs in the pull request's pipeline, never in your "
    "session. One heavy command at a time."
)

UNATTENDED_RULE = (
    "Unattended rule (`unattended: own-test-records`): the developer is away. Commits, pushes, the pull "
    "request, the card, browser QA and production reads go on without asking; the only external records "
    "you may create are this run's own test records, each named with `profile.qa_test_marker`, registered "
    "before it is created and deleted at the end. Stop and ask before any step that sends something to a "
    "person or a live automation, writes in production or deploys."
)


def relative_to(path, root):
    try:
        return path.relative_to(root)
    except ValueError:
        return path


def next_handoff(folder, role):
    """`handoffs/<role>-NN.md`: the next number after the role's handoff files already there."""
    numbers = [
        int(match.group(1))
        for path in (folder / HANDOFFS).glob(f"{role}-*.md")
        for match in [re.fullmatch(rf"{re.escape(role)}-(\d+)\.md", path.name)]
        if match
    ]
    return f"{HANDOFFS}/{role}-{max(numbers, default=0) + 1:02d}.md"


def gate_lines(repo):
    def listed(keys, note=""):
        return [f"`{key}`{note}: `{setting(repo, key)}`" for key in keys if setting(repo, key)]

    lines = []
    tests = listed(TEST_GATES[:1]) + listed(TEST_GATES[1:], " (limited to the touched test files)")
    if tests:
        lines.append("- tests of the files you touched: " + "; ".join(tests))
    changed = listed(CHANGED_FILE_GATES)
    if changed:
        lines.append("- on the changed files: " + "; ".join(changed))
    build = listed(BUILD_GATES)
    if build:
        lines.append("- when a frontend file changed: " + "; ".join(build))
    return lines or ["- none declared"]


def render_brief(root, profile_path, run, repo, role):
    if role not in ROLE_SKILL:
        raise ScriptError(f"unknown role `{role}`: one of {', '.join(ROLES)}")
    root = Path(root)
    skill, task = ROLE_SKILL[role]
    relative = relative_to(profile_path, root)
    work = run_folder(root, profile_path)
    folder = relative_to(work, root)
    lines = [
        f"# Brief - role `{role}` of `{run['feature']}`",
        "",
        f"Standing orders: `{folder}/{ORDERS}` - read them first; they bind you, and they hold the rules "
        "the developer added during the run.",
        f"Run profile: `{relative}` - read it next: it is the contract of this run "
        f"(track {run['track']}, mode {run['mode']}, workspace {run['workspace']}).",
        f"Worktree: `{root}` - the run's worktree: you are started from it and work only in it, with no "
        "isolation of your own (no second worktree) and never in another checkout of the repository; every "
        "path of this brief is relative to it.",
        f"Work folder: `{folder}/` - status, handoffs, findings, QA report, manifest and screenshots go here; never commit it.",
        f"Role: `{role}`.",
        f"Skill to load: `{skill}` (`.claude/skills/{skill}/SKILL.md`) - {task}.",
    ]
    if role == "orchestrator":
        restart = setting(repo, "restart_tool") or "none"
        lines += [
            "Restart: at each stage boundary, after writing your handoff file, restart this thread with a "
            f"fresh context through `profile.restart_tool`: `{restart}` (the local profile file of this "
            "machine sets it), and end the turn.",
            "With `none`, or when the restart fails twice, go on with the next stage in this session and say "
            "so in the status line; never end a turn to ask the developer how to continue.",
            "After the pull request: when `after_pr` of the run profile goes past the open pull request "
            f"(it is `{run.get('after_pr') or 'stop'}`), pass `--card <key or url>` to `after_pr.py run` on its "
            "first call, the card the pull request links, or `--card none` when it was opened without one - "
            f"`profile.ticket_system` is `{setting(repo, 'ticket_system') or 'none'}`, and where it is `notion` "
            "the script exits `2` without it, before anything is merged.",
            "After its merge and after its tag the script exits `4` and names the moment the card owes: write "
            "it through `cdv-notion-ticket` and run the script again.",
        ]
    if role in ("builder", "builder_risk"):
        fault = run.get("fault_injection") == "true"
        lines.append(
            "Fault injection: "
            + ("on - break each guard once, see its test fail, restore it." if fault else "off.")
        )
    references = sorted((root / ".claude" / "harness" / "references").glob("*.md"))
    lines += ["", "References (read the ones your step needs):"]
    lines += [f"- `{p.relative_to(root)}`" for p in references] or ["- none vendored in this checkout"]
    lines += ["", GATE_RULE]
    lines += gate_lines(repo)
    lines += [
        "",
        f"Handoff: end when your piece is done or when your context nears about 300k tokens (the "
        f"`context-line` hook says so after a tool call), whichever comes first: commit, then write `{folder}/{next_handoff(work, role)}` holding, checked by "
        "command, the HEAD sha, whether the tree is clean (`git status --porcelain`), each test command "
        "you ran with its result line, what is next, and what was not done. You get no second message: "
        "more work starts a new child from your handoff file.",
        f"Side findings: a problem outside your task goes into `{folder}/{FINDINGS}` as one numbered line "
        "(append); create no card and no ticket for it.",
        "",
        UNATTENDED_RULE,
        "",
        "Models: every child you start names its model from the role table (`role_target.py <role>`); "
        "never inherit, and Fable only when the user names it.",
        "Stops of this run: " + (", ".join(run.get("stops") or []) or "none") + ".",
        "",
    ]
    return "\n".join(lines)


def write_orders(root, profile_path):
    """standing-orders.md and handoffs/ in the work folder; an existing standing-orders.md is kept."""
    folder = run_folder(root, profile_path)
    (folder / HANDOFFS).mkdir(parents=True, exist_ok=True)
    orders = folder / ORDERS
    if orders.exists():
        return f"brief: {relative_to(orders, root)} kept (it may hold rules added during the run)"
    if not TEMPLATE.is_file():
        raise ScriptError(f"no standing-orders template at {TEMPLATE}")
    shutil.copyfile(TEMPLATE, orders)
    return f"brief: wrote {relative_to(orders, root)} and {relative_to(folder / HANDOFFS, root)}/"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".", help="repository root (default: the current directory)")
    parser.add_argument("--run", help="the run profile file (default: the only one under the root)")
    sub = parser.add_subparsers(dest="command", required=True)
    render = sub.add_parser("render")
    render.add_argument("role")
    orders = sub.add_parser("orders")
    # The same two options after the subcommand; with no default there, a value given before it is kept.
    for command in (render, orders):
        command.add_argument("--root", default=argparse.SUPPRESS, help="repository root")
        command.add_argument("--run", default=argparse.SUPPRESS, help="the run profile file")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        profile_path = find_run_profile(root, args.run).resolve()
        profile = load_run_profile(profile_path)
        if args.command == "orders":
            print(write_orders(root, profile_path))
        else:
            sys.stdout.write(render_brief(root, profile_path, profile, repo_profile(root), args.role))
    except ScriptError as error:
        print(f"brief: {error}", file=sys.stderr)
        return BAD_INPUT
    return OK


if __name__ == "__main__":
    sys.exit(main())

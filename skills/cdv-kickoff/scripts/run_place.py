#!/usr/bin/env python3
"""Where a kickoff run lives: its own fresh worktree, in the repository the request belongs to.

    run_place.py [--root <repo>] check
    run_place.py [--root <repo>] launch --signals <file> --request <file> [--answer <text> ...] [--folder <dir>]
    run_place.py [--root <repo>] move --run <run profile> [--prefix <prefix>] [--fallback]
    run_place.py [--root <repo>] move --early --feature <slug> --request <one line> [--prefix <prefix>] [--fallback]
    run_place.py [--root <repo>] adopt --run <run profile of the checkout the run came from>

Each subcommand prints `key: value` lines the session acts on; the first line, `place:`, names the
case. The host calls are profile keys (`worktree_tool`, `launch_tool`): this script names no host.

`check`   compares the harness `ref` of this checkout's lock with the one on the remote default
          branch. Exit 0 when it is current (or cannot be compared), 3 when it is older: the
          kickoff then moves before it reads the request, with `move --early`.
`launch`  reads the `repositories` signal. Exit 0 when this repository is among them (or the signal
          is a count): the run stays here. Exit 3 when the request belongs to another repository:
          it writes `handoffs/launch-NN.md` (the request word for word, the answers given, the
          signals) and prints the `launch_tool` call, or, with `launch_tool` `none`, the line to
          paste in a thread of that repository.
`move`    places a run that builds. `place: host` - call `worktree_tool` with the branch, the base
          and the continuation message printed, and end the turn. `place: cut` - `worktree_tool`
          is `none` (or `--fallback`): run the commands printed and go on from the worktree in the
          same session. `place: stay` - this thread already works in a linked worktree that holds
          nothing of its own: run the commands printed and stay. `place: here` - the run builds
          nothing (an investigation). Exit 0.
`adopt`   run from the worktree: brings the run profile and its work folder from the checkout the
          run came from. Exit 0, 3 when both places hold a run profile.

Exit 2 on a bad argument, a missing file or an invalid run profile.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # nothing written beside the vendored scripts
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_common import (  # noqa: E402
    BAD_INPUT,
    INVESTIGATE,
    OK,
    REFUSED,
    SLUG_RE,
    ScriptError,
    load_run_profile,
    repo_profile,
    run_folder,
    setting,
)

LOCK = ".claude/harness.lock"
REMOTE = "origin"
HANDOFFS = "handoffs"
ORDERS = "standing-orders.md"
SCRIPT = ".claude/skills/cdv-kickoff/scripts/run_place.py"
VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
FETCH_TIMEOUT = 5
GIT_TIMEOUT = 10
# What a thread the run moved away from says last (the kickoff's Step 6 holds the same sentence).
LAST_MESSAGE = (
    "this thread's last message says that it is finished, names the thread that now runs the work as "
    "the orchestrator, and says that nothing will come back to it; from then on it relays nothing"
)


def git(root, *args, timeout=GIT_TIMEOUT):
    """The output of a git command in `root`, stripped, or None when it fails or times out."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def checkout(root):
    """(main checkout, whether `root` is a linked worktree of it). A folder git does not know is its
    own main checkout."""
    common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    own = git(root, "rev-parse", "--path-format=absolute", "--git-dir")
    if not common or not own:
        return Path(root), False
    main = Path(common).parent if Path(common).name == ".git" else Path(root)
    return main, Path(common) != Path(own)


def default_branch(repo):
    return setting(repo, "default_branch") or "main"


def fetch(root, branch):
    """Bring the remote default branch up to date, five seconds at most; a failure changes nothing."""
    git(root, "fetch", "--quiet", REMOTE, branch, timeout=FETCH_TIMEOUT)


def base_ref(root, branch):
    """`origin/<branch>` when the checkout has it, else None."""
    ref = f"{REMOTE}/{branch}"
    return ref if git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}") is not None else None


# -- check: is this checkout's harness older than the default branch's? ----------------------


def lock_version(text):
    """((major, minor, patch), ref) of a lock file's `ref`, or (None, None)."""
    try:
        data = json.loads(text)
    except ValueError:
        return None, None
    ref = data.get("ref") if isinstance(data, dict) else None
    match = VERSION_RE.match(ref.strip()) if isinstance(ref, str) else None
    return (tuple(int(n) for n in match.groups()), ref.strip()) if match else (None, None)


def harness_refs(root, repo):
    """(this checkout's version, its ref, the default branch's version, its ref, the base ref); a
    side that cannot be read is (None, None)."""
    lock = Path(root) / LOCK
    mine, my_ref = lock_version(lock.read_text(encoding="utf-8")) if lock.is_file() else (None, None)
    base = base_ref(root, default_branch(repo))
    shown = git(root, "show", f"{base}:{LOCK}") if base else None
    theirs, their_ref = lock_version(shown) if shown else (None, None)
    return mine, my_ref, theirs, their_ref, base


def cmd_check(root, repo, _args):
    fetch(root, default_branch(repo))
    mine, my_ref, theirs, their_ref, base = harness_refs(root, repo)
    if mine is None or theirs is None:
        print("place: current (no harness ref to compare with the default branch's)")
        return OK
    if mine >= theirs:
        print(f"place: current (cdv-harness {my_ref}, {their_ref} on {base})")
        return OK
    print(f"place: older - this checkout runs cdv-harness {my_ref}, {base} runs {their_ref}")
    print("then: move before Step 1, so the screen comes from the current harness: name the feature's slug from "
          "the request's title, without reading further, and run the command below")
    print(f'run: python3 {SCRIPT} move --early --feature <slug> --request "<the request in one line: its link, or its '
          'first sentence>"')
    return REFUSED


# -- launch: a request of another repository -------------------------------------------------


def next_handoff(folder, role):
    numbers = [
        int(match.group(1))
        for path in (Path(folder) / HANDOFFS).glob(f"{role}-*.md")
        for match in [re.fullmatch(rf"{re.escape(role)}-(\d+)\.md", path.name)]
        if match
    ]
    return Path(folder) / HANDOFFS / f"{role}-{max(numbers, default=0) + 1:02d}.md"


def read_text(path, what):
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ScriptError(f"{what}: cannot read {path} ({getattr(error, 'strerror', None) or error})") from error


def named_repositories(signals):
    """The repository names of the `repositories` signal, [] when it is a count (it names none)."""
    value = signals.get("repositories") if isinstance(signals, dict) else None
    if isinstance(value, list) and value and all(isinstance(v, str) and v.strip() for v in value):
        return [v.strip() for v in value]
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return []
    raise ScriptError("signals: `repositories` is neither a list of repository names nor a count")


def cmd_launch(root, repo, args):
    signals_text = read_text(args.signals, "signals")
    try:
        signals = json.loads(signals_text)
    except ValueError as error:
        raise ScriptError(f"signals: not JSON ({error})") from error
    names = named_repositories(signals)
    here = setting(repo, "repo_name") or Path(root).name
    if not names or here in names:
        print(f"place: here - the request belongs to `{here}`")
        others = [name for name in names if name != here]
        if others:
            print("note: it also changes " + ", ".join(f"`{name}`" for name in others)
                  + ": one card, and one plan and one pull request per repository, each its own run in its own "
                  "repository, after this one")
        return OK
    request = read_text(args.request, "request")
    if not request.strip():
        raise ScriptError(f"request: {args.request} is empty")
    target, rest = names[0], names[1:]
    folder = Path(args.folder).resolve() if args.folder else Path(args.signals).resolve().parent
    handoff = next_handoff(folder, "launch")
    lines = [
        f"# Launch handoff - a request of `{target}`, asked in a thread of `{here}`",
        "",
        f"Run the kickoff (`cdv-kickoff`) in `{target}` from this file. The request belongs to `{target}`: the "
        f"thread it was asked in works in `{here}`, drives no run with another repository's profile, and is "
        "finished. The answers below were already given: do not ask them again. The signals were filled from "
        f"`{here}`: read the code of `{target}` and correct them before the proposal.",
    ]
    if rest:
        lines += ["", "The request also changes " + ", ".join(f"`{name}`" for name in rest)
                  + ": each is its own run in its own repository, after this one."]
    lines += ["", "## Request", "", "The request, word for word:", "", request.rstrip("\n"), "", "## Answers given", ""]
    lines += [f"- {answer}" for answer in args.answer or []] or ["None."]
    lines += ["", "## Signals", "", "```json", json.dumps(signals, indent=2, ensure_ascii=False), "```", ""]
    handoff.parent.mkdir(parents=True, exist_ok=True)
    handoff.write_text("\n".join(lines), encoding="utf-8")
    message = (
        f"Run the kickoff (`cdv-kickoff`) from the handoff file {handoff}: it holds the request word for word, "
        "the answers already given and the signals."
    )
    tool = setting(repo, "launch_tool")
    print(f"place: other - the request belongs to `{target}`, not to `{here}`")
    print(f"handoff: {handoff}")
    if tool:
        print(f"call: `profile.launch_tool`: {tool}")
        print(f"with: the project of the repository `{target}`, a fresh worktree from its default branch, and the "
              "message below")
        print(f"message: {message}")
        print(f"then: {LAST_MESSAGE}. If the call fails twice, give the developer the handoff file's path and the "
              "message above as the line to paste, and stop the run here")
    else:
        print(f"paste: in a thread of `{target}`: {message}")
        print("then: `profile.launch_tool` is `none`: give the developer the handoff file's path and the line to "
              "paste, and stop the run here")
    return REFUSED


# -- move: the run goes into its worktree ----------------------------------------------------


def branch_for(repo, feature, prefix):
    if not SLUG_RE.match(feature or ""):
        raise ScriptError(f"--feature: `{feature}` is not a kebab-case slug")
    prefixes = repo.get("branch_prefixes")
    prefixes = [p for p in prefixes if p] if isinstance(prefixes, list) else []
    if prefix is None:
        prefix = prefixes[0] if prefixes else "feat"
    elif prefixes and prefix not in prefixes:
        raise ScriptError(f"--prefix: `{prefix}` is not one of profile.branch_prefixes ({', '.join(prefixes)})")
    return f"{prefix}/{feature}"


def nothing_of_its_own(root, base):
    """(True, commits behind the base) when a linked worktree holds no commit the base lacks and no
    tracked change; (False, 0) otherwise."""
    if git(root, "merge-base", "--is-ancestor", "HEAD", base) is None:
        return False, 0
    if git(root, "status", "--porcelain", "--untracked-files=no") != "":
        return False, 0
    behind = git(root, "rev-list", "--count", f"HEAD..{base}")
    return (True, int(behind)) if behind is not None and behind.isdigit() else (False, 0)


def continuation(root, run_path, feature):
    """The message the next session of the moved thread starts from, and the handoff file it names."""
    folder = run_folder(root, run_path)
    handoff = next_handoff(folder, "orchestrator")
    try:
        relative_run = run_path.relative_to(root)
        relative_folder = folder.relative_to(root)
    except ValueError:
        relative_run, relative_folder = run_path, folder
    message = (
        f"Continue the kickoff run `{feature}` in this worktree as its orchestrator (`cdv-kickoff`, Step 6). "
        f"First run `python3 {SCRIPT} adopt --run {run_path}`: it brings the run profile and its work folder "
        f"here. Then read the standing orders `{relative_folder}/{ORDERS}`, the run profile `{relative_run}` and "
        f"the handoff file `{relative_folder}/{HANDOFFS}/{handoff.name}`, and go on with the stage "
        "`run_status.py show` names."
    )
    return message, handoff


def cmd_move(root, repo, args):
    run_path = None
    if args.early:
        if not args.feature or not (args.request or "").strip():
            raise ScriptError("move --early takes --feature <slug> and --request <one line>")
        if "\n" in args.request or "\r" in args.request:
            raise ScriptError("--request: one line (the request's link, or its first sentence)")
        feature = args.feature
    else:
        if not args.run:
            raise ScriptError("move takes --run <run profile> (or --early before the request is read)")
        run_path = Path(args.run)
        run_path = (run_path if run_path.is_absolute() else root / run_path).resolve()
        if not run_path.is_file():
            raise ScriptError(f"no run profile at {args.run}")
        run = load_run_profile(run_path)
        feature = run["feature"]
        if run.get("mode") == INVESTIGATE:
            print("place: here - an investigation builds nothing: no worktree, the run stays in this thread")
            return OK
    branch = branch_for(repo, feature, args.prefix)
    default = default_branch(repo)
    fetch(root, default)
    main, linked = checkout(root)
    base = base_ref(root, default) or f"{REMOTE}/{default}"

    if linked:
        fresh, behind = nothing_of_its_own(root, base)
        if fresh:
            print(f"place: stay - this thread already works in a worktree that holds nothing of its own: {root}")
            if behind:
                print(f"run: git merge --ff-only {base}")
            current = git(root, "symbolic-ref", "--short", "-q", "HEAD")
            if current != branch:
                print(f"run: git branch -m {branch}" if current else f"run: git switch -c {branch}")
            print("then: the run lives here; go on in this session"
                  + (", with Step 1" if args.early else ", with Step 6"))
            return OK

    tool = "" if args.fallback else setting(repo, "worktree_tool")
    again = f"python3 {SCRIPT} move " + (
        f'--early --feature {feature} --request "{args.request}"' if args.early else f"--run {run_path}"
    ) + (f" --prefix {args.prefix}" if args.prefix else "") + " --fallback"
    if tool:
        print(f"place: host - move this thread into the run's fresh worktree through `profile.worktree_tool`: {tool}")
        print(f"branch: {branch}")
        print(f"base: {base} (the remote default branch)")
        if args.early:
            message = (
                f"Run the kickoff (`cdv-kickoff`) from Step 0 on this request: {args.request.strip()} - this "
                f"worktree was cut for it on the branch `{branch}`, so its harness is the default branch's."
            )
        else:
            message, handoff = continuation(root, run_path, feature)
            print(f"write: {handoff} before the call (the request, the screen's answers, what is next)")
        print(f"message: {message}")
        print("then: end the turn; the next session goes on in the worktree by itself. If the call fails, run "
              f"`{again}` and take what it prints")
        return OK

    path = main.parent / f"{setting(repo, 'repo_name') or main.name}-{feature}"
    script = setting(repo, "worktree_setup_script")
    print("place: cut - " + ("the fallback" if args.fallback else "`profile.worktree_tool` is `none`")
          + ": cut the run's worktree from this session and run from it")
    if script:
        print(f"run: {script} {branch}")
        print(f"from: {main} (the main checkout); its last line is the worktree's path")
        print("if it fails: run the two git commands below instead, note it in the work folder and go on")
    print(f"run: git -C {main} fetch {REMOTE} {default}")
    print(f"run: git -C {main} worktree add -b {branch} {path} {REMOTE}/{default}")
    if args.early:
        print("then: go on in this session from the worktree, with Step 0 of the kickoff skill read from there "
              "(`.claude/skills/cdv-kickoff/SKILL.md` of the worktree)")
    else:
        print(f"then: `python3 {SCRIPT} --root <the worktree's path> adopt --run {run_path}`, and go on in this "
              "session from the worktree, with Step 6")
    return OK


# -- adopt: the run profile and its work folder follow the run -------------------------------


def cmd_adopt(root, _repo, args):
    source = Path(args.run)
    if not source.is_absolute():
        raise ScriptError("adopt --run takes the absolute path of the run profile in the checkout the run came from")
    if source.name == "run.yaml":
        slug = source.parent.name
        pairs = [(source.parent, root / ".specs" / "features" / slug)]
        target = pairs[0][1] / "run.yaml"
    elif source.name.startswith("RUN-") and source.suffix == ".yaml":
        target = root / source.name
        pairs = [(source, target), (source.with_suffix(""), root / source.stem)]
    else:
        raise ScriptError(f"{source} is not a run profile (run.yaml of a plan folder, or RUN-<slug>.yaml)")
    if source.resolve() == target.resolve():
        print(f"place: adopted - the run profile is already here: {target}")
        return OK
    if not source.is_file():
        if target.is_file():
            print(f"place: adopted - the run profile is already here: {target}")
            return OK
        raise ScriptError(f"no run profile at {source}, and none at {target}")
    if target.exists():
        raise ScriptError(f"both {source} and {target} hold a run profile: remove the one that is not this run's", REFUSED)
    for origin, destination in pairs:
        if not origin.exists():
            continue
        if destination.exists():
            raise ScriptError(f"{destination} already exists: move it away, then adopt again", REFUSED)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(origin), str(destination))
    print(f"place: adopted - the run profile is {target}")
    print("then: `git check-ignore` the run profile and its work folder, then `run_status.py show`")
    return OK


COMMANDS = {"check": cmd_check, "launch": cmd_launch, "move": cmd_move, "adopt": cmd_adopt}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".", help="repository root (default: the current directory)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    launch = sub.add_parser("launch")
    launch.add_argument("--signals", required=True, help="the signals file (signals.json of the work folder)")
    launch.add_argument("--request", required=True, help="a file holding the request word for word")
    launch.add_argument("--answer", action="append", metavar="TEXT", help="an answer the developer already gave")
    launch.add_argument("--folder", help="the work folder (default: the folder of the signals file)")
    move = sub.add_parser("move")
    move.add_argument("--run", help="the run profile, written and validated")
    move.add_argument("--early", action="store_true", help="before the request is read: the harness here is older")
    move.add_argument("--feature", help="with --early: the feature's slug")
    move.add_argument("--request", help="with --early: the request in one line")
    move.add_argument("--prefix", help="the branch prefix (default: the first of profile.branch_prefixes)")
    move.add_argument("--fallback", action="store_true", help="the host call failed: cut the worktree with git")
    adopt = sub.add_parser("adopt")
    adopt.add_argument("--run", required=True, help="the run profile's absolute path in the checkout the run came from")
    for command in (launch, move, adopt, sub.choices["check"]):
        command.add_argument("--root", default=argparse.SUPPRESS, help="repository root")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        return COMMANDS[args.command](root, repo_profile(root), args)
    except ScriptError as error:
        print(f"run_place: {error}", file=sys.stderr)
        return error.code


if __name__ == "__main__":
    sys.exit(main())

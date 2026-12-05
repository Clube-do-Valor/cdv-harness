"""Shared facts of a kickoff run: the run profile's keys and values, the stages of the chain, the
roles, where the run profile, its folder and the repository profile live, and the away flag.

Used by propose_profile.py, run_profile.py, run_status.py, role_target.py, brief.py and away.py,
which sit in the same directory, and by `bin/harness away` (the away flag). Standard library only.
"""

import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Exit codes of every kickoff script (door 9).
OK, INVALID, BAD_INPUT, REFUSED = 0, 1, 2, 3

# The stages a chain may hold, in the only order they run. `investigate` is a chain of its own.
STAGES = ["research", "grilling", "plan", "build", "verify", "review", "fix", "qa", "finalize", "watch", "ticket"]
INVESTIGATE = "investigate"
ALL_STAGES = STAGES + [INVESTIGATE]

# The run profile key whose value `none` or `0` skips a stage. `fix` takes the lists of both
# reviews, so it is skipped only when both `verify` and `review` are (`stage_skipped`).
STAGE_SKIP_KEY = {
    "grilling": "planning",
    "plan": "planning",
    "verify": "verify_rounds",
    "review": "review",
    "qa": "qa",
}
# Stages that run at the same time: after `build`, the tlc review and the code review start together
# on the same commit, and the stage after them waits for both.
PARALLEL_STAGES = ("verify", "review")

# Who runs each stage. `build` runs on the run profile's `builder_role`, in the orchestrator's own
# session when `builder: inline`.
STAGE_ROLE = {
    "research": "research",
    "grilling": "orchestrator",
    "plan": "orchestrator",
    "build": None,
    "verify": "verifier",
    "review": "reviewer",
    "fix": "fixer",
    "qa": "qa",
    "finalize": "orchestrator",
    "watch": "orchestrator",
    "ticket": "orchestrator",
    "investigate": "orchestrator",
}

ROLES = ["orchestrator", "builder", "builder_risk", "verifier", "reviewer", "fixer", "qa", "research", "judge"]
EFFORTS = ["low", "medium", "high", "xhigh", "max"]

OPTIONAL_STEPS = ["slack-draft", "mock-before-after", "blind-judges", "validation-page"]
STOP_EVENTS = ["plan-approval", "external-write", "production-write", "report"]

# Door 1: the scalar keys of the run profile and their sets. A tuple is an enum.
RUN_SCALARS = {
    "schema": ("1",),
    "feature": "slug",
    "track": ("small", "medium", "big", "urgent"),
    "mode": ("investigate", "plan-then-build", "autonomous", "step-by-step"),
    "planning": ("none", "tlc-spec-lean"),
    "workspace": ("main", "worktree"),
    "builder": ("inline", "child"),
    "builder_role": ("builder", "builder_risk"),
    "verify_rounds": ("0", "1", "2", "3"),
    "fault_injection": ("true", "false"),
    "review": ("none", "bugs-and-regressions"),
    "qa": ("none", "browser-local", "browser-external-test-records"),
    "unattended": ("own-test-records",),
}
# Door 1, the after-PR keys: optional, so a run profile written before them still validates. Absent
# means `after_pr: stop` and `approved_by: user`. `text` is the developer's words, one quoted line.
TEXT = "text"
AFTER_PR_STOP = "stop"
RUN_OPTIONAL = {
    "after_pr": (AFTER_PR_STOP, "merge-when-green", "merge-and-deploy"),
    "after_pr_sentence": TEXT,
    "approved_by": ("user", "judge"),
}
# Door 1 lists, and `chain` (settled additively, Landing row 10).
RUN_LISTS = {
    "optional": OPTIONAL_STEPS,
    "stops": STOP_EVENTS + ALL_STAGES,
    "chain": ALL_STAGES,
}
ROLE_KEYS = ["role_" + role for role in ROLES]

SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]*):(?:[ ]+(.*))?$")


class ScriptError(Exception):
    def __init__(self, message, code=BAD_INPUT):
        super().__init__(message)
        self.code = code


# -- the flat profile subset -----------------------------------------------------------------


def _scalar(text):
    text = text.strip()
    if not text or text.startswith("#"):
        return None
    if text[0] in "\"'":
        quote = text[0]
        if len(text) > 1 and text.endswith(quote):
            return text[1:-1]  # the whole line is one quoted value, quotes inside it kept
        end = text.find(quote, 1)
        return text[1:end] if end > 0 else text[1:]
    return re.split(r"\s#", text, maxsplit=1)[0].rstrip()


def parse_lines(text):
    """The flat subset the repository profile uses: `key: value`, and `key:` followed by `- item`
    lines. Returns (entries, errors): entries are (line number, key, value) where value is a str or
    a list; errors are (line number, message) for lines that are neither."""
    entries, errors, current = [], [], None
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped == "-" or stripped.startswith("- "):
            if current is None:
                errors.append((number, f"list item outside a list: {stripped}"))
                continue
            item = _scalar(stripped[1:])
            if item:
                current.append(item)
            continue
        match = LINE_RE.match(raw.rstrip())
        if not match or raw[:1] in (" ", "\t"):
            errors.append((number, f"not a `key: value` line: {stripped}"))
            current = None
            continue
        value = _scalar(match.group(2) or "")
        if value is None:
            current = []
            entries.append((number, match.group(1), current))
        else:
            entries.append((number, match.group(1), value))
            current = None
    return entries, errors


def parse_flat(text):
    """Key -> value of the flat subset; the last line of a key wins, malformed lines are ignored."""
    entries, _errors = parse_lines(text)
    return {key: value for _number, key, value in entries}


def render(values, scalars, lists):
    """The run profile as text: the scalar keys in order, then each list. A `text` value is quoted."""
    lines = [
        f'{key}: "{values[key]}"' if RUN_OPTIONAL.get(key) == TEXT else f"{key}: {values[key]}"
        for key in scalars
        if key in values
    ]
    for key in lists:
        lines.append(f"{key}:")
        lines += [f"  - {item}" for item in values.get(key, [])]
    return "\n".join(lines) + "\n"


# -- where things live -----------------------------------------------------------------------


def config_dir():
    """The machine's harness settings folder: `$XDG_CONFIG_HOME/cdv-harness` when that variable holds
    an absolute path, `~/.config/cdv-harness` otherwise."""
    base = os.environ.get("XDG_CONFIG_HOME", "")
    root = Path(base) if base and os.path.isabs(base) else Path.home() / ".config"
    return root / "cdv-harness"


def machine_file():
    """The machine settings file (door 1): the host calls and the other facts of this machine, read
    by every checkout and worktree of every repository. Never inside a repository."""
    return config_dir() / "machine.yaml"


_MACHINE_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]*):(?:[ ]+(.*))?$")


def machine_errors(text):
    """(line number, reason) of the first line of a machine file that is not flat YAML, or None.
    The same check runs in `harness_hook.py` and `prod-read`, which carry their own copy."""
    in_list, seen = False, set()
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "\t" in raw:
            return number, "a tab character"
        if stripped == "-" or stripped.startswith("- "):
            if not in_list:
                return number, "a list item with no `key:` line above it"
            continue
        match = _MACHINE_KEY_RE.match(raw.rstrip())
        if not match:
            return number, "not a `key: value` line"
        key, value = match.group(1), (match.group(2) or "").strip()
        if key in seen:
            return number, f"`{key}` twice"
        if value[:1] in ("[", "{", "|", ">", "&", "*", "!"):
            return number, "flow style, a block scalar, an anchor or a tag"
        seen.add(key)
        in_list = not value or value.startswith("#")
    return None


def machine_profile():
    """The machine file's keys, {} when it is absent. A file that is not flat YAML is left out whole,
    with one line on stderr naming the file and its first bad line."""
    path = machine_file()
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"cdv-harness: {path}: unreadable ({exc}); using the repository profile alone", file=sys.stderr)
        return {}
    error = machine_errors(text)
    if error:
        print(f"cdv-harness: {path}:{error[0]}: {error[1]}; using the repository profile alone", file=sys.stderr)
        return {}
    return parse_flat(text)


def repo_profile(root):
    """The repository profile, the machine file over it, and the checkout's local profile over both
    (`profile.yaml` < `machine.yaml` < `profile.local.yaml`, door 1); {} when none exists."""
    base = Path(root) / ".claude" / "harness" / "profile.yaml"
    values = parse_flat(base.read_text(encoding="utf-8")) if base.is_file() else {}
    values.update(machine_profile())
    local = base.with_name("profile.local.yaml")
    if local.is_file():
        values.update(parse_flat(local.read_text(encoding="utf-8")))
    return values


# Keys that hold something private to one developer (the voice guide is written from their own
# messages): accepted in the machine file and in `profile.local.yaml`, refused in a repository's
# committed `profile.yaml` by `run_profile.py validate` and by `harness sync`.
PRIVATE_KEYS = ("voice_guide",)


def private_key_problems(root):
    """(profile.yaml path, line number, key) of each private key the repository's committed profile
    sets. Reads `profile.yaml` alone, never the merged profile: the same key from the machine file
    or the local profile is where it belongs."""
    base = Path(root) / ".claude" / "harness" / "profile.yaml"
    try:
        entries, _errors = parse_lines(base.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return []
    return [(base, number, key) for number, key, value in entries
            if key in PRIVATE_KEYS and setting({key: value}, key)]


def private_key_line(path, number, key):
    return (f"{path}:{number}: {key}: private, never in a repository's profile.yaml: set it in the machine"
            f" file ({machine_file()}) or in profile.local.yaml")


def profile_root(start):
    """The nearest folder at or above `start` that holds `.claude/harness/profile.yaml`, or None."""
    path = Path(start).resolve()
    for folder in (path, *path.parents):
        if (folder / ".claude" / "harness" / "profile.yaml").is_file():
            return folder
    return None


def setting(values, key):
    """A scalar value, or "" when the key is missing, empty or `none`."""
    value = values.get(key)
    if not isinstance(value, str) or value.strip().lower() in ("", "none"):
        return ""
    return value.strip()


def run_profiles(root):
    root = Path(root)
    found = sorted((root / ".specs" / "features").glob("*/run.yaml")) + sorted(root.glob("RUN-*.yaml"))
    return [p for p in found if p.is_file()]


def find_run_profile(root, explicit=None):
    """The run profile named by --run, or the only one under the root; ScriptError(2) otherwise."""
    if explicit:
        path = Path(explicit)
        if not path.is_absolute():
            path = Path(root) / path
        if not path.is_file():
            raise ScriptError(f"no run profile at {explicit}")
        return path
    found = run_profiles(root)
    if not found:
        raise ScriptError(
            "no run profile: write .specs/features/<slug>/run.yaml (or RUN-<slug>.yaml at the root) with cdv-kickoff first"
        )
    if len(found) > 1:
        names = ", ".join(str(p.relative_to(root)) for p in found)
        raise ScriptError(f"several run profiles ({names}): pass --run <file>")
    return found[0]


def run_folder(root, profile_path):
    """The feature's work folder: the plan folder that holds run.yaml, or RUN-<slug>/ at the root."""
    profile_path = Path(profile_path)
    if profile_path.name == "run.yaml":
        return profile_path.parent
    return Path(root) / profile_path.stem


def load_run_profile(path):
    """The values of a run profile that `run_profile.py validate` accepts; ScriptError(2) otherwise."""
    from run_profile import validate_text  # noqa: PLC0415 - sibling module

    text = Path(path).read_text(encoding="utf-8")
    problems = validate_text(text)
    if problems:
        raise ScriptError(f"{path}: invalid run profile, run `run_profile.py validate` ({problems[0]})")
    return parse_flat(text)


def stage_role(stage, run):
    if stage == "build":
        return "orchestrator" if run.get("builder") == "inline" else run.get("builder_role", "builder")
    return STAGE_ROLE.get(stage)


def stage_skipped(stage, run):
    if stage == "fix":
        return all(stage_skipped(review, run) for review in PARALLEL_STAGES)
    key = STAGE_SKIP_KEY.get(stage)
    return key is not None and str(run.get(key, "")).strip() in ("none", "0")


def state_dir():
    """The machine's harness state folder: `$XDG_STATE_HOME/cdv-harness` when that variable holds an
    absolute path, `~/.local/state/cdv-harness` otherwise. The status page lives there."""
    base = os.environ.get("XDG_STATE_HOME", "")
    root = Path(base) if base and os.path.isabs(base) else Path.home() / ".local" / "state"
    return root / "cdv-harness"


# -- the after-PR path ------------------------------------------------------------------------
#
# `cdv-rollout/scripts/after_pr.py` keeps what it has done in `after-pr.json` of the run's work
# folder: `merged` (the merge commit), `tag`, `card` (the run's card, `none` when it has none),
# `owed` (the card moment the last event owes: `merged` or `deployed`), `written` (the moments the
# card was seen to hold) and `skipped` (a moment left unwritten, with the reason given). The status
# page reads `owed` and `skipped` from it.

AFTER_PR_FILE = "after-pr.json"
CARD_MOMENTS = ("merged", "deployed")


def after_pr_state(folder):
    """What the after-PR path has done in this run; {} when it has not run, or its file is not JSON."""
    import json  # noqa: PLC0415 - only this reader needs it

    try:
        data = json.loads((Path(folder) / AFTER_PR_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def card_owed(folder):
    """The card moment the run's last merge or deploy still owes (`merged`, `deployed`), or ""."""
    owed = after_pr_state(folder).get("owed")
    return owed if owed in CARD_MOMENTS else ""


def card_skipped(folder):
    """The card moments the run went on without (`--card-skip`) and has not seen written since."""
    state = after_pr_state(folder)
    skipped, written = state.get("skipped"), state.get("written")
    skipped = skipped if isinstance(skipped, dict) else {}
    written = written if isinstance(written, list) else []
    return [moment for moment in CARD_MOMENTS if moment in skipped and moment not in written]


# -- the away flag (door 4) ------------------------------------------------------------------
#
# One file, `<state dir>/away`, holding one ISO 8601 UTC expiry line (`2026-12-01T08:00:00Z`);
# absent or past means off. `harness away` writes it; the kickoff (`away.py`) and `prod-write` read
# it through `away_until`.

AWAY_FILE = "away"
AWAY_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_PLUS_HOURS_RE = re.compile(r"^\+([0-9]+)h$")


def away_path():
    """The away flag file of this machine."""
    return state_dir() / AWAY_FILE


def _utc(now):
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)


def parse_iso(text):
    """An ISO 8601 time as an aware UTC datetime, or None. `Z` and an offset are taken as written;
    a time with neither is the machine's clock."""
    text = text.strip()
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.astimezone()  # the machine's local time
    return moment.astimezone(timezone.utc).replace(microsecond=0)


def parse_until(text, now=None):
    """The expiry of `--until`: an ISO time or `+Nh` (N whole hours from now). ScriptError(2) when it
    is neither, or not after now."""
    now = _utc(now)
    match = _PLUS_HOURS_RE.match(text.strip())
    try:
        until = now + timedelta(hours=int(match.group(1))) if match else parse_iso(text)
    except OverflowError:
        until = None
    if until is None:
        raise ScriptError(f"--until: `{text}` is neither an ISO time (2026-12-01T08:00) nor +<hours>h (+8h)")
    if until <= now:
        raise ScriptError(f"--until: {until.strftime(AWAY_FORMAT)} is not in the future")
    return until


def away_until(now=None, path=None):
    """The expiry while the away flag is on, else None (no flag file, or its time is past `now`).
    ScriptError(3) when the flag file exists but cannot be read or holds no ISO time: each caller
    decides what that means (the kickoff asks the developer, `prod-write` refuses)."""
    path = Path(path) if path is not None else away_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ScriptError(f"away flag {path}: cannot read it ({error.strerror})", REFUSED) from error
    lines = [line for line in text.splitlines() if line.strip()]
    until = parse_iso(lines[0]) if len(lines) == 1 else None
    if until is None:
        raise ScriptError(f"away flag {path}: holds no ISO time", REFUSED)
    return until if until > _utc(now) else None


def write_away(until, path=None):
    """Set the flag: the expiry as one UTC line, written whole (a temporary file, then a rename)."""
    path = Path(path) if path is not None else away_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(until.astimezone(timezone.utc).strftime(AWAY_FORMAT) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def clear_away(path=None):
    """Remove the flag; nothing to do when it is absent."""
    path = Path(path) if path is not None else away_path()
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def away_line(now=None, path=None):
    """The one line `harness away` prints: `away: on until <UTC> (<local> local time)` or `away: off`."""
    try:
        until = away_until(now, path)
    except ScriptError as error:
        return f"away: off ({error})"
    if until is None:
        return "away: off"
    local = until.astimezone().strftime("%Y-%m-%d %H:%M")
    return f"away: on until {until.strftime(AWAY_FORMAT)} ({local} local time)"

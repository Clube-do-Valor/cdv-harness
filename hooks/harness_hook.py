"""Shared helpers of the cdv-harness hooks.

A PreToolUse hook reads the tool call as JSON on stdin, exits 0 to let it run and 2 to block it;
what it prints on stderr reaches the model as the reason. A PostToolUse hook (card-check) runs after
the call, so its exit 2 cannot undo it: the stderr reaches the model beside the tool result. Every
hook fails open: a missing profile, input that is not JSON or any unexpected error lets the call
run, because a broken hook must never stop a session.

Vendored by `harness sync` to `.claude/harness/hooks/`, beside the repository profile one level
up (`.claude/harness/profile.yaml`), and by `harness sync --user` to `<config dir>/harness/hooks/`,
where there is no profile. Standard library only.
"""

import json
import os
import re
import shlex
import sys
from pathlib import Path

ALLOW = 0
BLOCK = 2


def harness_dir():
    return Path(__file__).resolve().parent.parent


def repo_root():
    return harness_dir().parent.parent


def _scalar(text):
    text = text.strip()
    if not text or text.startswith("#"):
        return None
    if text[0] in "\"'":
        quote = text[0]
        end = text.find(quote, 1)
        return text[1:end] if end > 0 else text[1:]
    return re.split(r"\s#", text, maxsplit=1)[0].rstrip()


def parse_profile(text):
    """The flat profile subset: `key: value`, and `key:` followed by `- item` lines."""
    values, list_key = {}, None
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped == "-" or stripped.startswith("- "):
            if list_key is not None:
                item = _scalar(stripped[1:])
                if item:
                    values[list_key].append(item)
            continue
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_.-]*):(?:[ ]+(.*))?$", raw.rstrip())
        if not match or raw[:1] == " ":
            list_key = None
            continue
        value = _scalar(match.group(2) or "")
        if value is None:
            values[match.group(1)] = []
            list_key = match.group(1)
        else:
            values[match.group(1)] = value
            list_key = None
    return values


def machine_file():
    """The machine settings file (door 1): `$XDG_CONFIG_HOME/cdv-harness/machine.yaml` when that
    variable holds an absolute path, `~/.config/cdv-harness/machine.yaml` otherwise."""
    base = os.environ.get("XDG_CONFIG_HOME", "")
    root = Path(base) if base and os.path.isabs(base) else Path.home() / ".config"
    return root / "cdv-harness" / "machine.yaml"


_MACHINE_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]*):(?:[ ]+(.*))?$")


def machine_errors(text):
    """(line number, reason) of the first line that is not flat YAML, or None; the same check as
    cdv-kickoff's `run_common.machine_errors`."""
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
    """The machine file's keys, {} when absent; a file that is not flat YAML is left out whole, with
    one line on stderr naming the file and its first bad line."""
    path = "machine.yaml"
    try:
        path = machine_file()
        if not path.is_file():
            return {}
        text = path.read_text(encoding="utf-8")
    except (OSError, RuntimeError, UnicodeDecodeError) as exc:
        print(f"cdv-harness: {path}: unreadable ({exc}); using the repository profile alone", file=sys.stderr)
        return {}
    error = machine_errors(text)
    if error:
        print(f"cdv-harness: {path}:{error[0]}: {error[1]}; using the repository profile alone", file=sys.stderr)
        return {}
    return parse_profile(text)


def load_profile():
    """The repository profile, the machine file over it and the checkout's local profile over both
    (`profile.yaml` < `machine.yaml` < `profile.local.yaml`, door 1), or None when the repository
    has no profile."""
    base = harness_dir() / "profile.yaml"
    if not base.is_file():
        return None
    profile = parse_profile(base.read_text(encoding="utf-8"))
    profile.update(machine_profile())
    local = base.with_name("profile.local.yaml")
    if local.is_file():
        profile.update(parse_profile(local.read_text(encoding="utf-8")))
    return profile


def setting(profile, key):
    """A scalar profile value, or "" when the key is missing, empty or `none`."""
    value = profile.get(key)
    if not isinstance(value, str) or value.strip().lower() in ("", "none"):
        return ""
    return value.strip()


def read_event():
    """The whole hook input from stdin as a dict, or None when stdin is not a JSON object. A
    PostToolUse hook needs more than the call: `tool_response` (or `error` after a failure),
    `tool_use_id` and `session_id`."""
    try:
        data = json.loads(sys.stdin.read())
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def read_call():
    """(tool_name, tool_input) from stdin, or None when stdin is not a JSON tool call."""
    data = read_event()
    if data is None:
        return None
    tool_input = data.get("tool_input")
    return str(data.get("tool_name") or ""), tool_input if isinstance(tool_input, dict) else {}


OPERATORS = {";", "&&", "||", "|", "&", "|&", "(", ")", "{", "}", "!", ";;"}


def _lex(command):
    lexer = shlex.shlex(command.replace("\n", " ; ").replace("`", " ; "), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def lex(command):
    """The words of a shell command with operators as their own tokens, quoted words kept whole. A
    command shlex cannot split (an unbalanced quote, an apostrophe in a heredoc body) is split at
    whitespace and operators instead."""
    try:
        return _lex(command)
    except ValueError:
        return re.findall(r"[;&|()]+|[^\s;&|()]+", command)


def tokens(command, depth=0):
    """The words of a shell command with operators as their own tokens. A quoted word that holds a
    command of its own (`bash -c "..."`) is opened up, so what it runs is seen too."""
    words = lex(command)
    out = []
    for word in words:
        if depth < 3 and re.search(r"\s", word):
            out += ["("] + tokens(word, depth + 1) + [")"]
        elif word != "$":
            out.append(word)
    return out


def segments(command):
    """The simple commands of a shell command line: lists of words split at the operators."""
    current, out = [], []
    for word in tokens(command):
        if word in OPERATORS or set(word) <= set(";&|()"):
            if current:
                out.append(current)
            current = []
        else:
            current.append(word)
    if current:
        out.append(current)
    return out


# A heredoc operator (`<<EOF`, `<<-EOF`, `<< 'EOF'`, `<<"EOF"`, `<<\EOF`), never a here-string `<<<`.
# Groups: 1 the `-`, 2 a single-quoted delimiter, 3 a double-quoted one, 4 a backslash before a bare
# one (`\EOF`, which quotes it), 5 a bare one. A quoted delimiter means bash expands nothing in the body.
HEREDOC_RE = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|(\\)?([A-Za-z0-9_.-]+))")
# The operators that end a simple command on one line; `>&` and `&>` are redirections, not `&`.
LINE_SPLIT_RE = re.compile(r"\|\||&&|\|&?|;|(?<![<>])&(?!>)")
FILE_WRITERS = ("cat", "tee")


def _writes_to_file(line, start):
    """True when the heredoc whose operator starts at `start` of `line` goes only into a file:
    its simple command is `cat` with a `>`/`>>` redirection to a file, or `tee <file>`, and its
    output is not piped on. Anything else (a shell, `ssh`, a pipe, a word that cannot be read)
    is False, so the body stays a command."""
    pieces, offset = [], 0
    for match in LINE_SPLIT_RE.finditer(line):
        pieces.append((offset, match.start(), match.group()))
        offset = match.end()
    pieces.append((offset, len(line), ""))
    for begin, end, operator in pieces:
        if not begin <= start < end:
            continue
        if operator.startswith("|"):
            return False
        text = HEREDOC_RE.sub(" ", line[begin:end])
        try:
            words = shlex.split(text)
        except ValueError:
            return False
        words = command_words(words)
        if not words:
            return False
        name, rest = words[0].rsplit("/", 1)[-1], words[1:]
        if name == "tee":
            files = [w for w in rest if not w.startswith("-")]
            return bool(files) and all(_is_plain_file(w) for w in files)
        if name != "cat":
            return False
        targets = []
        for index, word in enumerate(rest):
            target = None
            if re.match(r"^\d?>>?$", word):
                target = rest[index + 1] if index + 1 < len(rest) else None
            elif re.match(r"^\d?>>?[^>&]", word):
                target = re.sub(r"^\d?>>?", "", word)
            if target and not target.startswith("&") and target not in ("/dev/stdout", "/dev/stderr"):
                targets.append(target)
        # Every target must be a file: a process substitution (`cat > >(bash)`) is a shell.
        return bool(targets) and all(_is_plain_file(t) for t in targets)
    return False


def _is_plain_file(word):
    """A redirection or `tee` target that names a file, not a process substitution (`>(bash)`,
    `(bash)`) or a word built by a command (`$(...)`, a backtick)."""
    return not word.startswith(("(", ">(", "<(")) and "$(" not in word and "`" not in word


def _substitutions(body):
    """The `$(...)` and backtick spans of an unquoted heredoc body: bash runs them when it expands
    the body. A span that never closes runs to the end of the body, so it is still read."""
    spans, i, n = [], 0, len(body)
    while i < n:
        char = body[i]
        if char == "\\":
            i += 2
        elif body.startswith("$(", i):
            depth, j = 0, i + 1
            while j < n:
                depth += (body[j] == "(") - (body[j] == ")")
                j += 1
                if depth == 0:
                    break
            spans.append(body[i:j])
            i = j
        elif char == "`":
            end = body.find("`", i + 1)
            end = n if end < 0 else end + 1
            spans.append(body[i:end])
            i = end
        else:
            i += 1
    return spans


def drop_file_heredocs(command):
    """The command without the bodies of the heredocs written to a file (`cat > notes.md <<EOF`):
    such a body is text, never run. The body of a heredoc fed to anything else (`bash <<EOF`,
    `ssh host <<EOF`, a pipe, a process substitution) stays, so its lines are still read as commands.
    An unquoted delimiter lets bash expand the body, so a body written to a file keeps its `$(...)`
    and backtick spans, which run; with a quoted delimiter (`'EOF'`, `"EOF"`, `\\EOF`) nothing is
    expanded and the whole body goes."""
    lines = command.split("\n")
    out, index = [], 0
    while index < len(lines):
        line = lines[index]
        out.append(line)
        index += 1
        for match in HEREDOC_RE.finditer(line):
            strip_tabs = match.group(1) == "-"
            quoted = match.group(2) is not None or match.group(3) is not None or match.group(4) is not None
            delimiter = next(g for g in (match.group(2), match.group(3), match.group(5)) if g is not None)
            drop = _writes_to_file(line, match.start())
            body_lines = []
            while index < len(lines):
                body = lines[index]
                index += 1
                if (body.lstrip("\t") if strip_tabs else body) == delimiter:
                    if not drop:
                        body_lines.append(body)
                    break
                body_lines.append(body)
            if not drop:
                out += body_lines
            elif not quoted:
                out += _substitutions("\n".join(body_lines))
    return "\n".join(out)


def command_words(segment):
    """The segment without its leading `VAR=value` assignments."""
    index = 0
    while index < len(segment) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", segment[index]):
        index += 1
    return segment[index:]


def run(main):
    """Run a hook's main(call, profile) -> (code, message), failing open on any error."""
    try:
        call = read_call()
        if call is None:
            return ALLOW
        profile = load_profile()
        if profile is None:
            return ALLOW
        code, message = main(call[0], call[1], profile)
    except Exception:  # a broken hook must never stop a session
        return ALLOW
    if code == BLOCK and message:
        print(message, file=sys.stderr)
    return BLOCK if code == BLOCK else ALLOW


def entry(main):
    sys.exit(run(main))

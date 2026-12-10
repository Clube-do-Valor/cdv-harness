"""The core at HEAD, synced into a fixture consumer: what travels with the checkout."""

import ast
import json
import os
import re
import subprocess
import sys
import unittest
import urllib.parse
from pathlib import Path

from helpers import REPO_ROOT, HarnessTestCase, load_tool, skill_text

# Built by concatenation so that this file does not itself name the removed skills.
REMOVED = ["cdv-" + "plan-feature", "cdv-" + "flows", "cdv-" + "interactive-qa"]
REFERENCES = [
    "naming-language.md",
    "module-opt-in.md",
    "production-safety.md",
    "worktree-safe-commands.md",
    "qa-fixtures.md",
]
# The one relative link no core change can resolve: a selftest fixture of the third-party
# tlc-spec-lean embeds an image that its selftest.py writes at run time, and third-party skills are
# copied verbatim from upstream, never edited here. Any other broken link fails.
THIRD_PARTY_UNRESOLVED = {".claude/skills/tlc-spec-lean/scripts/fixtures/plan.md -> captures/billing--card-form.png"}
LINK_RE = re.compile(r"\[[^\]\n]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
PROFILE_KEY_RE = re.compile(r"(?<![\w/.-])profile\.([a-z][a-z0-9_]*)(?![a-z0-9_])(<[a-z_]+>)?(?!\.[a-z])")


def core_files():
    """Every file of the core checkout: tracked, or untracked and not ignored."""
    proc = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        check=True,
    )
    names = sorted({n for n in proc.stdout.decode().split("\0") if n})
    return [n for n in names if (REPO_ROOT / n).is_file() and not (REPO_ROOT / n).is_symlink()]


def strip_code(text):
    out, fence = [], None
    for line in text.splitlines():
        marker = line.lstrip()[:3]
        if marker in ("```", "~~~"):
            fence = None if fence == marker else (fence or marker)
            out.append("")
            continue
        out.append("" if fence else re.sub(r"`[^`]*`", "", line))
    return "\n".join(out)


def relative_links(text):
    for target in LINK_RE.findall(strip_code(text)):
        if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith(("#", "/")):
            continue
        if any(c in target for c in "<>{}*"):
            continue  # a placeholder, not a path
        path = urllib.parse.unquote(target.split("#", 1)[0].split("?", 1)[0])
        if path:
            yield target, path


class CoreReleaseTest(HarnessTestCase):
    def snapshot(self, extra=None, skip=()):
        files = {}
        for name in core_files():
            if name in skip:
                continue
            path = REPO_ROOT / name
            files[name] = (path.read_bytes().decode("utf-8", "surrogateescape"), bool(path.stat().st_mode & 0o111))
        files.update(extra or {})
        return files

    def make_release_core(self, previous=None):
        """A core whose tag v9.0.0 holds the files of this checkout; with `previous`, v8.0.0 holds
        those files plus `previous` first."""
        core = self.tmp / "release-core"
        core.mkdir()
        self.git(core, "init", "-q", "-b", "main")
        if previous is not None:
            self.write_snapshot(core, self.snapshot(previous))
            self.git(core, "add", "-A")
            self.git(core, "commit", "-q", "-m", "chore: previous")
            self.git(core, "tag", "-a", "v8.0.0", "-m", "v8.0.0")
            for relative in previous:
                (core / relative).unlink()
        self.write_snapshot(core, self.snapshot())
        self.git(core, "add", "-A")
        self.git(core, "commit", "-q", "-m", "chore: release")
        self.git(core, "tag", "-a", "v9.0.0", "-m", "v9.0.0")
        return core

    def write_snapshot(self, root, files):
        for relative, (content, executable) in files.items():
            path = Path(root) / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode("utf-8", "surrogateescape"))
            path.chmod(0o755 if executable else 0o644)

    def synced(self, previous=None):
        core = self.make_release_core(previous)
        repo = self.make_consumer()
        if previous is not None:
            first = self.sync(repo, core, "v8.0.0")
            self.assertEqual(first.returncode, 0, first.stderr)
            self.commit_all(repo, "chore: sync previous")
        result = self.sync(repo, core, "v9.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        return repo

    def test_sync_vendors_tlc_spec_lean_and_locks_it(self):
        repo = self.synced()
        self.assertTrue((repo / ".claude/skills/tlc-spec-lean/SKILL.md").is_file())
        self.assertIn(".claude/skills/tlc-spec-lean", self.read_lock(repo)["paths"])
        entry = json.loads((REPO_ROOT / "third-party.json").read_text())["skills"]["tlc-spec-lean"]
        self.assertNotIn("vendor", entry)

    def test_sync_over_the_previous_tag_removes_the_three_skills(self):
        previous = {f"skills/{name}/SKILL.md": (skill_text(name), False) for name in REMOVED}
        previous[f"skills/{REMOVED[0]}/references/notes.md"] = ("Notes.\n", False)
        core = self.make_release_core(previous)
        repo = self.make_consumer()
        self.sync(repo, core, "v8.0.0")
        self.commit_all(repo, "chore: sync previous")
        for name in REMOVED:
            self.assertTrue((repo / ".claude/skills" / name / "SKILL.md").is_file(), name)
        result = self.sync(repo, core, "v9.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        lock = self.read_lock(repo)
        for name in REMOVED:
            with self.subTest(skill=name):
                self.assertFalse((repo / ".claude/skills" / name).exists())
                self.assertNotIn(f".claude/skills/{name}", lock["paths"])
                self.assertFalse(any(p.startswith(f".claude/skills/{name}/") for p in lock["files"]))

    def test_no_core_file_but_the_changelog_names_a_removed_skill(self):
        found = []
        for name in core_files():
            if name == "CHANGELOG.md":
                continue
            text = (REPO_ROOT / name).read_bytes().decode("utf-8", "replace")
            for number, line in enumerate(text.splitlines(), 1):
                for removed in REMOVED:
                    if removed in line:
                        found.append(f"{name}:{number}: {removed}")
            for removed in REMOVED:
                if removed in name:
                    found.append(f"{name}:0: {removed}")
        self.assertEqual(found, [])

    def test_sync_vendors_the_five_references_and_locks_them(self):
        repo = self.synced()
        for name in REFERENCES:
            with self.subTest(reference=name):
                self.assertTrue((repo / ".claude/harness/references" / name).is_file())
        self.assertIn(".claude/harness/references", self.read_lock(repo)["paths"])

    def test_every_relative_link_in_the_synced_consumer_resolves(self):
        repo = self.synced()
        sources = sorted((repo / ".claude/skills").rglob("*.md")) + sorted((repo / ".claude/harness/references").rglob("*.md"))
        self.assertTrue(sources)
        broken = []
        checked = 0
        for source in sources:
            for target, path in relative_links(source.read_text(encoding="utf-8")):
                checked += 1
                if not (source.parent / path).is_file():
                    broken.append(f"{source.relative_to(repo)} -> {target}")
        instructions = (repo / "CLAUDE.md").read_text()
        house = load_tool().extract_house(instructions)
        self.assertIsNotNone(house)
        for target, path in relative_links(house):
            checked += 1
            if not (repo / path).is_file():
                broken.append(f"CLAUDE.md (house block) -> {target}")
        self.assertGreater(checked, 0)
        self.assertEqual([b for b in broken if b not in THIRD_PARTY_UNRESOLVED], [])

    def test_schema_declares_every_cited_profile_key(self):
        schema = load_tool().parse_schema_text((REPO_ROOT / "profile.schema.yaml").read_text())
        variables = schema["variables"]
        families = schema.get("families") or {}
        missing = set()
        cited = 0
        for name in core_files():
            if not (name.startswith(("skills/", "references/")) or name == "instructions/house.md"):
                continue
            text = (REPO_ROOT / name).read_bytes().decode("utf-8", "replace")
            for key, placeholder in PROFILE_KEY_RE.findall(text):
                if key == "yaml":
                    continue
                cited += 1
                if placeholder:
                    if key not in families:
                        missing.add(f"{key}{placeholder} ({name})")
                elif key not in variables:
                    missing.add(f"{key} ({name})")
        self.assertGreater(cited, 50)
        self.assertEqual(sorted(missing), [])

    def test_verify_passes_on_a_consumer_synced_at_head(self):
        repo = self.synced()
        lock = self.read_lock(repo)
        self.assertEqual(lock["schema"], 1)
        self.assertIsInstance(lock["hooks"], list)
        self.assertTrue(lock["hooks"])
        self.assertIn(".claude/harness/hooks", lock["paths"])
        self.assertIn(".claude/harness/references", lock["paths"])
        result = self.verify(repo)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("harness: vendored core matches v9.0.0", result.stdout)

    def test_deny_covers_the_new_vendored_directories(self):
        repo = self.synced()
        deny = json.loads((repo / ".claude/settings.json").read_text())["permissions"]["deny"]
        self.assertIn("Edit(/.claude/harness/hooks/**)", deny)
        self.assertIn("Edit(/.claude/harness/references/**)", deny)


def house_text():
    return (REPO_ROOT / "instructions" / "house.md").read_text()


def skill(name):
    return (REPO_ROOT / "skills" / name / "SKILL.md").read_text()


def one_line(text):
    return " ".join(text.split())


class HouseBlockTest(unittest.TestCase):
    def test_house_block_drops_the_two_asks_and_states_the_five_rules(self):
        text = one_line(house_text())
        for absent in (
            r"ask the programmer whether to search",
            r"whether documentation should be created or updated",
            r"ask (the programmer|the user|them) whether to (search|look)",
        ):
            with self.subTest(absent=absent):
                self.assertNotRegex(text, re.compile(absent, re.I))
        for present in (
            r"search first, always",
            r"every child.{0,40}names? its model.{0,80}role table",
            r"fable only when the user names it",
            r"plan with `tlc-spec-lean`",
            r"start a feature with `cdv-kickoff`",
        ):
            with self.subTest(present=present):
                self.assertRegex(text, re.compile(present, re.I))

    def test_house_block_names_the_wait_tool_through_the_profile(self):
        text = one_line(house_text())
        waiting = re.search(r"\*\*Waiting:\*\*(.*?)(?= - \*\*|$)", text)
        self.assertIsNotNone(waiting)
        rule = waiting.group(1)
        self.assertRegex(rule, r"never `sleep N`")
        self.assertRegex(rule, r"wait tool named in `profile\.wait_tool`")
        self.assertRegex(rule, r"`profile\.wait_tool` missing or `none`")
        # The block names no host tool of its own: the wait tool is the profile's value.
        self.assertNotRegex(rule, r"`Monitor`|mcp__")
        schema = load_tool().parse_schema_text((REPO_ROOT / "profile.schema.yaml").read_text())
        entry = schema["variables"]["wait_tool"]
        self.assertEqual((entry["type"], entry["required"]), ("string", False))
        self.assertRegex(entry["description"], r"default `none`")
        self.assertNotIn("mcp__", entry["description"])


class SkillProseTest(unittest.TestCase):
    def test_debug_hands_a_larger_fix_to_kickoff(self):
        text = one_line(skill("cdv-debug"))
        self.assertRegex(text, re.compile(r"larger than small.{0,120}hands? (it )?off to `cdv-kickoff`", re.I))
        self.assertRegex(text, re.compile(r"invoke `cdv-kickoff`", re.I))

    def test_finalize_gate_reads_the_review_and_the_fix_pass(self):
        # tlc-spec-lean 3.2.0 closes a feature with one review (review.md) and one fix pass (the
        # `**Fix pass:** done` line beside the `**Review:**` line); its Verify phase is gone.
        text = one_line(skill("cdv-finalize"))
        gate = re.search(r"Review gate \(`tlc-spec-lean` branches\).{0,1600}", text)
        self.assertIsNotNone(gate)
        gate = gate.group(0)
        self.assertIn("`.specs/features/<f>/review.md`", gate)
        self.assertRegex(gate, r"`\*\*Review:\*\*` line.{0,160}`\*\*Fix pass:\*\* done` line")
        self.assertRegex(gate, r"`plan\.md`.{0,60}`request\.md`")
        self.assertRegex(gate, r"`python3 \.claude/skills/tlc-spec-lean/scripts/check_commit\.py[^`]*`")
        self.assertRegex(gate, re.compile(r"otherwise.{0,80}refuse to commit", re.I))
        self.assertRegex(gate, re.compile(r"no `review\.md`.{0,200}send the tlc review now.{0,120}\(`references/review\.md`\)", re.I))
        self.assertRegex(gate, re.compile(r"no `\*\*Fix pass:\*\* done` line.{0,200}one fix pass", re.I))
        for gone in ("validate_verification", "verification.md", "references/verify.md", "Verifier gate"):
            self.assertNotIn(gone, text)

    def test_code_review_offers_apply_on_a_colleagues_branch_and_asks_before_push(self):
        text = one_line(skill("cdv-code-review"))
        self.assertRegex(text, re.compile(r"colleague's branch.{0,300}offer.{0,120}apply(ing)? the findings on that branch", re.I))
        self.assertRegex(text, re.compile(r"ask before pushing", re.I))
        self.assertNotRegex(text, re.compile(r"never\*\* routed to `cdv-apply-review`", re.I))


TLC = REPO_ROOT / "skills" / "tlc-spec-lean"
# Every script a 3.x copy of tlc-spec-lean shipped, and the artifacts its earlier copies wrote that
# 3.2.0 no longer names. A house text that cites one of them must find it in the copy on disk, so
# the next upstream copy that drops a file fails here instead of at a consumer's run.
TLC_SCRIPTS = [
    "check_commit.py",
    "check_proofs.py",
    "lean_config.py",
    "lessons.py",
    "selftest.py",
    "validate_checks.py",
    "validate_plan.py",
    "validate_verification.py",
]
TLC_ARTIFACTS = ["verification.md", "checks.md", "proofs.md", "screens.md"]


def house_files():
    """The house skills, the shared references, the house block and the profile schema."""
    for name in core_files():
        if name.startswith("skills/tlc-spec-lean/"):
            continue
        if name.startswith(("skills/", "references/")) or name in ("profile.schema.yaml", "instructions/house.md"):
            yield name


class TlcSpecLeanCitationTest(unittest.TestCase):
    maxDiff = None

    def test_house_text_names_only_existing_tlc_spec_lean_files(self):
        prose = "\n".join(
            p.read_text(encoding="utf-8") for p in [TLC / "SKILL.md", *sorted((TLC / "references").glob("*.md"))]
        )
        missing, cited = [], 0
        for name in house_files():
            text = (REPO_ROOT / name).read_bytes().decode("utf-8", "replace")
            for number, line in enumerate(text.splitlines(), 1):
                where = f"{name}:{number}"
                for rel in re.findall(r"skills/tlc-spec-lean/([\w./<>-]*)", line):
                    rel = rel.rstrip(".")
                    if "<" in rel:
                        continue
                    cited += 1
                    if not (TLC / rel).exists():
                        missing.append(f"{where}: skills/tlc-spec-lean/{rel}")
                for script in TLC_SCRIPTS:
                    if re.search(r"(?<![\w-])" + re.escape(script), line):
                        cited += 1
                        if not (TLC / "scripts" / script).is_file():
                            missing.append(f"{where}: {script}")
                for ref in re.findall(r"tlc-spec-lean`?[^|]{0,60}?references/([\w-]+\.md)", line):
                    cited += 1
                    if not (TLC / "references" / ref).is_file():
                        missing.append(f"{where}: tlc-spec-lean references/{ref}")
                for artifact in TLC_ARTIFACTS:
                    if re.search(r"(?<![\w-])" + re.escape(artifact), line) and artifact not in prose:
                        missing.append(f"{where}: {artifact} (tlc-spec-lean no longer writes it)")
                if re.search(r"tlc-spec-lean`? Verifier|Verifier of `?tlc-spec-lean|Verify phase", line):
                    missing.append(f"{where}: the Verifier of tlc-spec-lean (gone in 3.2.0)")
        self.assertGreater(cited, 2)
        self.assertEqual(missing, [])


# The release this branch carries (v0.6.0): what its changelog names.
PREVIOUS_TAG = "v0.5.0"
PREVIOUS_TAG_COMMIT = "ab288bc"  # v0.5.0, the commit the release branch was cut from
NEW_RUN_PROFILE_KEYS = []
NEW_PROFILE_KEYS = [
    "config_dirs",
    "launch_tool",
    "context_line",
    "cmd_local_stack",
    "voice_guide",
]
RENAMED_PROFILE_KEYS = {}
NEW_COMMANDS = [
    "`harness doctor",
    "`harness worktrees --docker`",
    "`harness sync --user`",
    "`checkout-fresh`",
    "`context-line`",
    "`run_place.py`",
    "`qa_report.py upload`",
    "`card_contract.py check --moment merged|deployed`",
    "`--card <key or url>`",
    "`--card-skip <reason>`",
    "`after-pr.json`",
    "`bb pipelines --tag <tag>`",
    "`--tag <tag>`",
    "`--remote`",
    "`~/.config/cdv-harness/machine.yaml`",
    "`old_layout_since`",
    "`repositories`",
]
# What each breaking entry of the release names, one list per entry.
BREAKING_CHANGES = [
    ["`## Resumo`", "`Para o agente`", "`**Objetivo:**`", "`## Fechamento`", "`since`", "`old_layout_since`",
     "whose first line is `## Resumo`"],
    ["`harness-age`", "`checkout-fresh`", "`harness sync --user`"],
    ["`after_pr.py run`", "`--card <key or url>`", "exits `4`", "`profile.ticket_system` is `notion`"],
]
DEPENDENCY_FILES = re.compile(r"(^|/)(requirements[^/]*\.txt|pyproject\.toml|package\.json|setup\.py|setup\.cfg|Pipfile)$")


def changelog_sections():
    """[(heading, body)] of CHANGELOG.md, in file order."""
    text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    parts = re.split(r"^## (.+?)[ \t]*$", text, flags=re.M)
    return [(parts[i], parts[i + 1]) for i in range(1, len(parts), 2)]


def schema_keys(text):
    return set(load_tool().parse_schema_text(text)["variables"])


def python_sources():
    """Every Python file of the core outside tests/: `*.py`, and the scripts whose shebang runs python."""
    for name in core_files():
        if name.startswith("tests/"):
            continue
        path = REPO_ROOT / name
        if name.endswith(".py"):
            yield name, path
            continue
        with path.open("rb") as f:
            first = f.readline(200)
        if first.startswith(b"#!") and b"python" in first:
            yield name, path


def is_standard_library(module):
    names = getattr(sys, "stdlib_module_names", None)  # Python 3.10+
    if names is not None:
        return module in names
    # Python 3.8 and 3.9: the module is built in, frozen, or found under the interpreter's stdlib
    # directory and not under a site-packages one.
    import importlib.util
    import sysconfig

    spec = importlib.util.find_spec(module)
    if spec is None:
        return False
    origin = spec.origin or ""
    if origin in ("built-in", "frozen"):
        return True
    stdlib = os.path.realpath(sysconfig.get_paths()["stdlib"])
    return os.path.realpath(origin).startswith(stdlib + os.sep) and "site-packages" not in origin


class ReleaseTest(unittest.TestCase):
    maxDiff = None

    def release_text(self):
        """The entries above `## v0.5.0`: `## Unreleased` until the tag, `## v0.6.0` once `release`
        has cut the heading."""
        sections = changelog_sections()
        headings = [h for h, _ in sections]
        self.assertIn(PREVIOUS_TAG, headings)
        above = sections[: headings.index(PREVIOUS_TAG)]
        if "v0.6.0" in headings:  # cut: what lands under `## Unreleased` after it is the next release's
            above = [(h, body) for h, body in above if h == "v0.6.0"]
        return "".join(body for _, body in above)

    def test_changelog_names_the_breaking_change_and_every_new_key(self):
        headings = [h for h, _ in changelog_sections()]
        # Every shipped tag has its own heading, newest first, under `## Unreleased`.
        tagged = [h for h in headings if h.startswith("v")]
        self.assertEqual(headings[0], "Unreleased")
        self.assertEqual(tagged[-6:], ["v0.5.0", "v0.4.0", "v0.3.0", "v0.2.1", "v0.2.0", "v0.1.0"])
        # Above the previous tag: `## Unreleased` alone, or over the one heading `release` cut from it.
        self.assertIn(tagged[:-6], ([], ["v0.6.0"]))
        self.assertEqual(len(headings), len(set(headings)))
        sections = dict(changelog_sections())
        self.assertIn("**The card contract:**", sections["v0.4.0"])
        self.assertIn("**New skill `cdv-notion`:**", sections["v0.4.0"])
        self.assertIn("**New skill `cdv-kickoff`:**", sections["v0.3.0"])
        self.assertNotIn("**New skill `cdv-kickoff`:**", sections["v0.4.0"])
        # The previous release keeps its own entries, and this one does not repeat them.
        self.assertIn("**Breaking - one verification round:**", sections["v0.5.0"])
        self.assertIn("**Away mode:**", sections["v0.5.0"])

        text = self.release_text()
        self.assertNotIn("**Away mode:**", text)
        entries = [line for line in text.splitlines() if line.startswith("- ")]
        breaking = [line for line in entries if line.startswith("- **Breaking")]
        # The breaking changes come first, and each names what a consumer meets.
        self.assertEqual(entries[: len(breaking)], breaking)
        self.assertEqual(len(breaking), len(BREAKING_CHANGES))
        for names in BREAKING_CHANGES:
            with self.subTest(breaking=names[0]):
                self.assertTrue(any(all(name in e for name in names) for e in breaking), names)
        # The day the card layout starts is the one the contract ships.
        contract = json.loads((REPO_ROOT / "skills/cdv-notion-ticket/scripts/card-contract.json").read_text())
        for day in ("since", "old_layout_since"):
            self.assertIn(f"`{contract['names'][day]}`", breaking[0])
        # What a consumer does after the sync is said in one entry.
        after = [e for e in entries if e.startswith("- **After `harness sync`")]
        self.assertEqual(len(after), 1)
        for name in ("`cmd_local_stack`", "`harness sync <tag> --user`", "`~/.config/cdv-harness/machine.yaml`", "`harness doctor`"):
            self.assertIn(name, after[0])

        def named(key):  # `key` or `key: <values>`
            return re.search(r"`" + re.escape(key) + r"(`|:)", text)

        missing = []
        for key in NEW_RUN_PROFILE_KEYS + NEW_PROFILE_KEYS:
            if not named(key):
                missing.append(key)
        for command in NEW_COMMANDS:
            if command not in text:
                missing.append(command)
        for old, new in RENAMED_PROFILE_KEYS.items():
            if not any(f"`{old}`" in e and f"`{new}`" in e for e in breaking):
                missing.append(f"breaking rename {old} -> {new}")
        # The schema's own diff against the previous tag, when that commit is in the clone.
        shown = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "show", f"{PREVIOUS_TAG_COMMIT}:profile.schema.yaml"],
            capture_output=True,
            text=True,
        )
        if shown.returncode == 0:
            before = schema_keys(shown.stdout)
            now = schema_keys((REPO_ROOT / "profile.schema.yaml").read_text())
            for key in sorted(now - before):
                if not named(key):
                    missing.append(f"{key} (new in profile.schema.yaml)")
            for key in sorted(before - now):
                if not any(f"`{key}`" in e for e in breaking):
                    missing.append(f"{key} (gone from profile.schema.yaml, not named as breaking)")
            self.assertEqual(sorted(now - before), sorted(NEW_PROFILE_KEYS))
        self.assertEqual(missing, [])

    def test_core_scripts_import_only_the_standard_library(self):
        sources = list(python_sources())
        # A module of the core itself (`run_common`, `harness_hook`, ...), imported beside its script.
        local = {p.stem for _, p in sources if p.suffix == ".py"}
        self.assertGreater(len(sources), 20)
        foreign = []
        for name, path in sources:
            tree = ast.parse(path.read_bytes(), filename=name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    modules = [node.module]
                else:
                    continue
                for module in modules:
                    top = module.split(".")[0]
                    if top in local or top == "__future__" or is_standard_library(top):
                        continue
                    foreign.append(f"{name}:{node.lineno}: {module}")
        self.assertEqual(foreign, [])
        # Door 7: no dependency manifest anywhere in the core.
        self.assertEqual([n for n in core_files() if DEPENDENCY_FILES.search(n)], [])


if __name__ == "__main__":
    unittest.main()

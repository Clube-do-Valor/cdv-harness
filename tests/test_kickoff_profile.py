"""cdv-kickoff: the signals become a proposed run profile, the run profile is validated, and the
skill holds the conversation around them (S1)."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import REPO_ROOT, HarnessTestCase

SCRIPTS = REPO_ROOT / "skills" / "cdv-kickoff" / "scripts"
SKILL = REPO_ROOT / "skills" / "cdv-kickoff" / "SKILL.md"

# A small request: every signal present, nothing that raises the track.
BASE_SIGNALS = {
    "feature": "invoice-export",
    "intent": "build",
    "files_estimate": 3,
    "migration": "none",
    "new_screen": False,
    "screen_audience_other": False,
    "changes_existing_screen": False,
    "appearance_decision": False,
    "external_integration": [],
    "external_integration_changed": False,
    "access_kernel": False,
    "money_or_contract": False,
    "one_way_door": False,
    "repositories": 1,
    "origin": "direct",
    "waiting_reply": False,
    "owner_must_validate": False,
    "no_precedent": False,
}
MEDIUM = {"files_estimate": 6}
BIG = {"files_estimate": 6, "repositories": 2}
TRACKS = {"small": {}, "medium": MEDIUM, "big": BIG}
# Every track the kickoff screen offers as an answer; `urgent` is never derived from the signals.
ANSWERED_TRACKS = ("small", "medium", "big", "urgent")
# Every signal set the tests propose from: each derived track, each intent, risky or not, screens.
SIGNAL_SETS = [
    dict(TRACKS[track], intent=intent, **extra)
    for track in TRACKS
    for intent in ("build", "investigate")
    for extra in ({}, {"access_kernel": True}, {"new_screen": True}, {"external_integration": ["crm"]})
]


def parse(text):
    """The flat run profile format, read independently of the scripts: scalars and `- item` lists."""
    values, current = {}, None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("- "):
            current.append(line[2:].strip())
            continue
        key, _sep, value = line.partition(":")
        value = value.strip()
        if value:
            values[key] = value
            current = None
        else:
            current = values[key] = []
    return values


# Where `run_status.py` writes the machine's status page during these tests: never the real home.
STATE_HOME = tempfile.TemporaryDirectory(prefix="harness-state-")


def script(name, *args, cwd=None, env=None):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        cwd=str(cwd) if cwd else None,
        env=env if env is not None else dict(os.environ, XDG_STATE_HOME=STATE_HOME.name),
    )


def sentences(text):
    """The skill's prose as sentences, bullets and table rows, code spans kept, formatting dropped."""
    text = re.sub(r"\*\*|__", "", text)
    parts = []
    for block in re.split(r"\n\s*\n|\n(?=\s*(?:[-*]|\d+\.|\|) )", text):
        block = " ".join(block.split())
        parts += [p for p in re.split(r"(?<=[.!?])\s+(?=[A-Z`(])", block) if p]
    return parts


def assert_skill_sentence(case, text, *patterns):
    """Some one sentence of `text` holds every pattern; returns the sentences that do."""
    regexes = [re.compile(p, re.I) for p in patterns]
    found = [s for s in sentences(text) if all(r.search(s) for r in regexes)]
    case.assertTrue(found, f"no sentence of {SKILL.name} holds all of {patterns}")
    return found


def step_text(number):
    """The text of `## Step <number>` of the kickoff skill, up to the next step."""
    text = SKILL.read_text(encoding="utf-8")
    match = re.search(rf"^## Step {number} .*?(?=^## )", text, re.M | re.S)
    if not match:
        raise AssertionError(f"{SKILL.name} has no `## Step {number}` section")
    return match.group(0)


class ProposeCase(HarnessTestCase):
    def propose(self, *answers, **overrides):
        signals = dict(BASE_SIGNALS, **overrides)
        args = ["--signals", json.dumps(signals)]
        for answer in answers:
            args += ["--answer", answer]
        proc = script("propose_profile.py", *args)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return parse(proc.stdout)

    def on_track(self, track, **overrides):
        return self.propose(**dict(TRACKS[track], **overrides))


class ProposeProfileTest(ProposeCase):
    def test_three_files_is_small(self):
        self.assertEqual(self.propose(files_estimate=3)["track"], "small")

    def test_four_files_is_medium(self):
        self.assertEqual(self.propose(files_estimate=4)["track"], "medium")

    def test_schema_migration_is_medium(self):
        self.assertEqual(self.propose(files_estimate=2, migration="schema")["track"], "medium")

    def test_new_screen_alone_is_medium(self):
        self.assertEqual(self.propose(files_estimate=2, new_screen=True)["track"], "medium")

    def test_each_big_signal_makes_the_track_big(self):
        cases = {
            "new screen for another audience": {"new_screen": True, "screen_audience_other": True},
            "external integration written to, one file": {
                "external_integration": ["crm"], "external_integration_changed": True, "files_estimate": 1},
            "access kernel": {"access_kernel": True},
            "two repositories": {"repositories": 2},
            "data migration": {"migration": "data"},
        }
        for name, overrides in cases.items():
            with self.subTest(signal=name):
                self.assertEqual(self.propose(**overrides)["track"], "big")
        self.assertEqual(self.propose(migration="schema")["track"], "medium")

    def test_repositories_signal_names_the_repositories_or_counts_them(self):
        # The names are what tells the kickoff a request belongs elsewhere; a bare count still reads.
        self.assertEqual(self.propose(repositories=["app"])["track"], "small")
        self.assertEqual(self.propose(repositories=["app", "billing"])["track"], "big")
        self.assertEqual(self.propose(repositories=1)["track"], "small")
        for bad in ([], [""], ["app", 2], 0, True, "app"):
            with self.subTest(repositories=bad):
                proc = script("propose_profile.py", "--signals", json.dumps(dict(BASE_SIGNALS, repositories=bad)))
                self.assertEqual(proc.returncode, 2, proc.stdout)
                self.assertIn("`repositories`", proc.stderr)
                self.assertEqual(proc.stdout, "")

    def test_small_is_autonomous_without_planning(self):
        profile = self.on_track("small")
        self.assertEqual(profile["track"], "small")
        self.assertEqual((profile["mode"], profile["planning"]), ("autonomous", "none"))

    def test_medium_and_big_plan_then_build_with_tlc_spec_lean(self):
        for track in ("medium", "big"):
            with self.subTest(track=track):
                profile = self.on_track(track)
                self.assertEqual(profile["track"], track)
                self.assertEqual((profile["mode"], profile["planning"]), ("plan-then-build", "tlc-spec-lean"))

    def test_investigate_intent_wins_on_every_track(self):
        for track in TRACKS:
            with self.subTest(track=track):
                profile = self.on_track(track, intent="investigate")
                self.assertEqual(profile["track"], track)
                self.assertEqual(profile["mode"], "investigate")

    def test_each_risk_signal_picks_builder_risk_and_fault_injection(self):
        for signal in ("access_kernel", "money_or_contract", "one_way_door"):
            with self.subTest(signal=signal):
                profile = self.on_track("medium", **{signal: True})
                self.assertEqual((profile["builder_role"], profile["fault_injection"]), ("builder_risk", "true"))

    def test_no_risk_signal_picks_builder_without_fault_injection(self):
        for track in TRACKS:
            with self.subTest(track=track):
                profile = self.on_track(track)
                self.assertEqual((profile["builder_role"], profile["fault_injection"]), ("builder", "false"))

    def test_verify_rounds_are_one_on_every_track(self):
        # One verification round on every track (breaking: it was 0/2/3 by track).
        for track in TRACKS:  # the track the signals derive
            with self.subTest(track=track):
                profile = self.on_track(track)
                self.assertEqual((profile["track"], profile["verify_rounds"]), (track, "1"))
        for track in ANSWERED_TRACKS:  # the track the developer answers on the kickoff screen
            with self.subTest(answer=track):
                profile = self.propose(f"track={track}")
                self.assertEqual((profile["track"], profile["verify_rounds"]), (track, "1"))

    def test_review_follows_the_track(self):
        for track, review in (("small", "none"), ("medium", "bugs-and-regressions"), ("big", "bugs-and-regressions")):
            with self.subTest(track=track):
                self.assertEqual(self.on_track(track)["review"], review)

    def test_qa_follows_the_screen_and_integration_signals(self):
        self.assertEqual(self.propose()["qa"], "none")
        self.assertEqual(self.propose(new_screen=True)["qa"], "browser-local")
        self.assertEqual(self.propose(changes_existing_screen=True)["qa"], "browser-local")
        self.assertEqual(self.propose(new_screen=True, external_integration=["crm"])["qa"], "browser-external-test-records")

    def test_read_only_integration_does_not_count_toward_big(self):
        cases = [
            ("no integration, 5 files", {"external_integration": [], "external_integration_changed": False,
                                         "files_estimate": 5}, "medium"),
            ("integration written to", {"external_integration": ["crm"], "external_integration_changed": True}, "big"),
            ("integration only read, 2 files", {"external_integration": ["crm"], "external_integration_changed": False,
                                                "files_estimate": 2}, "small"),
        ]
        for name, overrides, track in cases:
            with self.subTest(case=name):
                self.assertEqual(self.propose(**overrides)["track"], track)
        # The new signal is required like every other: missing or not a boolean exits 2 naming it.
        signals = dict(BASE_SIGNALS)
        del signals["external_integration_changed"]
        for bad in (signals, dict(BASE_SIGNALS, external_integration_changed="yes")):
            proc = script("propose_profile.py", "--signals", json.dumps(bad))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("external_integration_changed", proc.stderr)

    def test_urgent_track_derives_inline_without_plan_and_one_round(self):
        for name, signals in (("small", {}), ("medium", MEDIUM), ("big", BIG), ("risky", {"access_kernel": True})):
            with self.subTest(signals=name):
                profile = self.propose("track=urgent", **signals)
                self.assertEqual(
                    {key: profile[key] for key in ("track", "planning", "builder", "verify_rounds", "review", "qa")},
                    {"track": "urgent", "planning": "none", "builder": "inline", "verify_rounds": "1",
                     "review": "bugs-and-regressions", "qa": "none"},
                )
        for screen in ("new_screen", "changes_existing_screen"):
            with self.subTest(screen=screen):
                self.assertEqual(self.propose("track=urgent", **{screen: True})["qa"], "browser-local")
        for signals in SIGNAL_SETS:  # chosen by the developer, never derived
            with self.subTest(derived=signals):
                self.assertNotEqual(self.propose(**signals)["track"], "urgent")

    def test_step_by_step_answer_sets_the_mode(self):
        for track in ANSWERED_TRACKS:
            with self.subTest(track=track):
                profile = self.propose(f"track={track}", "mode=step-by-step")
                self.assertEqual((profile["track"], profile["mode"]), (track, "step-by-step"))
                self.assertEqual(profile["stops"], profile["chain"])
        self.assertSentence(r"step by step", r"`--answer mode=step-by-step`")

    def test_workspace_is_always_worktree_and_main_still_validates(self):
        for signals in SIGNAL_SETS:
            with self.subTest(signals=signals):
                self.assertEqual(self.propose(**signals)["workspace"], "worktree")
        for track in ANSWERED_TRACKS:
            with self.subTest(answer=track):
                self.assertEqual(self.propose(f"track={track}")["workspace"], "worktree")
        refused = script("propose_profile.py", "--signals", json.dumps(BASE_SIGNALS), "--answer", "workspace=main")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("workspace", refused.stderr)
        # A run profile written on v0.4.0 - `workspace: main`, none of the after-PR keys - still validates.
        old = self.tmp / "old-run.yaml"
        old.write_text(VALID_RUN)
        self.assertIn("workspace: main\n", VALID_RUN)
        self.assertNotIn("after_pr", VALID_RUN)
        validated = script("run_profile.py", "validate", old)
        self.assertEqual(validated.returncode, 0, validated.stdout)

    def test_merge_and_deploy_records_after_pr_and_his_sentence(self):
        words = "merge and deploy it when it's green, \"tag it\" = done # today"
        args = ["--signals", json.dumps(dict(BASE_SIGNALS, **MEDIUM)),
                "--answer", "after_pr=merge-and-deploy", "--answer", f"after_pr_sentence={words}"]
        proc = script("propose_profile.py", *args)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertIn("after_pr: merge-and-deploy", lines)
        self.assertIn(f'after_pr_sentence: "{words}"', lines)
        out = self.tmp / "run.yaml"
        out.write_text(proc.stdout)
        validated = script("run_profile.py", "validate", out)
        self.assertEqual(validated.returncode, 0, validated.stdout)
        # Whoever reads the run profile later (the rollout) gets his words back unchanged.
        read = subprocess.run(
            [sys.executable, "-c", "import sys; from run_common import parse_flat; "
             "print(parse_flat(open(sys.argv[1], encoding='utf-8').read())['after_pr_sentence'])", str(out)],
            capture_output=True, text=True, cwd=str(SCRIPTS), env={"PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(read.returncode, 0, read.stderr)
        self.assertEqual(read.stdout, words + "\n")
        # No sentence, no record: a merge without his words is refused, naming the key.
        bare = script("propose_profile.py", "--signals", json.dumps(BASE_SIGNALS), "--answer", "after_pr=merge-and-deploy")
        self.assertEqual(bare.returncode, 2)
        self.assertIn("after_pr_sentence", bare.stderr)
        self.assertSentence(r"merge.and.deploy|merge and deploy", r"after_pr_sentence=",r"(his|the developer's) (own )?words",
                            r"unchanged")

    def assertSentence(self, *patterns):
        return assert_skill_sentence(self, SKILL.read_text(encoding="utf-8"), *patterns)

    def test_builder_inline_for_small_child_otherwise(self):
        for track, builder in (("small", "inline"), ("medium", "child"), ("big", "child")):
            with self.subTest(track=track):
                self.assertEqual(self.on_track(track)["builder"], builder)

    def test_optional_steps_follow_their_signals(self):
        cases = [
            ({"origin": "chat-thread"}, "slack-draft"),
            ({"waiting_reply": True}, "slack-draft"),
            ({"appearance_decision": True}, "mock-before-after"),
            ({"changes_existing_screen": True}, "mock-before-after"),
            ({"new_screen": True, "screen_audience_other": True}, "blind-judges"),
            ({"owner_must_validate": True}, "validation-page"),
        ]
        for overrides, step in cases:
            with self.subTest(signal=overrides):
                self.assertEqual(self.propose(**overrides)["optional"], [step])
        for track in TRACKS:
            with self.subTest(track=track, signal=None):
                self.assertEqual(self.on_track(track)["optional"], [])

    def test_stops_follow_the_mode(self):
        self.assertEqual(self.on_track("medium")["stops"], ["plan-approval", "external-write", "production-write"])
        self.assertEqual(self.on_track("small")["stops"], ["external-write", "production-write"])
        self.assertEqual(self.on_track("medium", intent="investigate")["stops"], ["report"])
        for track in TRACKS:
            with self.subTest(track=track, mode="step-by-step"):
                profile = self.propose("mode=step-by-step", **TRACKS[track])
                self.assertEqual(profile["mode"], "step-by-step")
                self.assertGreater(len(profile["chain"]), 5)
                self.assertEqual(profile["stops"], profile["chain"])

    def test_unattended_is_always_own_test_records(self):
        for track in TRACKS:
            for intent in ("build", "investigate"):
                with self.subTest(track=track, intent=intent):
                    self.assertEqual(self.on_track(track, intent=intent)["unattended"], "own-test-records")

    def test_research_first_only_when_big_without_precedent(self):
        def first_stages(**overrides):
            proc = script("propose_profile.py", "--signals", json.dumps(dict(BASE_SIGNALS, **overrides)))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            repo = self.tmp / f"repo-{len(list(self.tmp.iterdir()))}"
            run_yaml = repo / ".specs" / "features" / "invoice-export" / "run.yaml"
            run_yaml.parent.mkdir(parents=True)
            run_yaml.write_text(proc.stdout)
            show = script("run_status.py", "--root", repo, "show")
            self.assertEqual(show.returncode, 0, show.stderr)
            return [line.split()[0] for line in show.stdout.splitlines()]

        stages = first_stages(no_precedent=True, **BIG)
        self.assertEqual(stages[0], "research")
        self.assertNotIn("research", first_stages(no_precedent=False, **BIG))
        medium = first_stages(no_precedent=True, **MEDIUM)
        self.assertNotIn("research", medium)
        self.assertIn("build", medium)

    def test_missing_or_bad_signal_exits_2_naming_the_key(self):
        signals = dict(BASE_SIGNALS)
        del signals["files_estimate"]
        proc = script("propose_profile.py", "--signals", json.dumps(signals))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("files_estimate", proc.stderr)
        self.assertEqual(proc.stdout, "")
        proc = script("propose_profile.py", "--signals", json.dumps(dict(BASE_SIGNALS, migration="sometimes")))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("migration", proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_answer_track_derives_the_keys_that_follow(self):
        profile = self.propose("track=big")
        self.assertEqual(
            (profile["track"], profile["mode"], profile["verify_rounds"], profile["workspace"]),
            ("big", "plan-then-build", "1", "worktree"),
        )
        bad = script("propose_profile.py", "--signals", json.dumps(BASE_SIGNALS), "--answer", "track=huge")
        self.assertEqual(bad.returncode, 2)
        self.assertIn("track", bad.stderr)

    def test_optional_none_empties_and_out_writes_the_file(self):
        # Signals that propose two optional steps; the answer `none` declines them all.
        signals = {"owner_must_validate": True, "waiting_reply": True}
        self.assertEqual(self.propose(**signals)["optional"], ["slack-draft", "validation-page"])
        self.assertEqual(self.propose("optional=none", **signals)["optional"], [])

        out = self.tmp / "work" / "run.yaml"
        args = ["--signals", json.dumps(dict(BASE_SIGNALS, **signals)), "--answer", "optional=none"]
        printed = script("propose_profile.py", *args)
        written = script("propose_profile.py", *args, "--out", out)
        self.assertEqual(written.returncode, 0, written.stderr)
        self.assertEqual(written.stdout, "")
        self.assertEqual(out.read_text(), printed.stdout)
        self.assertEqual(parse(out.read_text())["optional"], [])
        validated = script("run_profile.py", "validate", out)
        self.assertEqual(validated.returncode, 0, validated.stdout)

        refused = script("propose_profile.py", "--signals", json.dumps(dict(BASE_SIGNALS, migration="sometimes")),
                         "--out", self.tmp / "refused.yaml")
        self.assertEqual(refused.returncode, 2)
        self.assertFalse((self.tmp / "refused.yaml").exists())


VALID_RUN = """schema: 1
feature: invoice-export
track: medium
mode: plan-then-build
planning: tlc-spec-lean
workspace: main
builder: child
builder_role: builder
verify_rounds: 2
fault_injection: false
review: bugs-and-regressions
qa: browser-local
unattended: own-test-records
role_builder: personal sonnet high
optional:
  - mock-before-after
stops:
  - plan-approval
  - external-write
  - production-write
chain:
  - grilling
  - plan
  - build
  - verify
  - review
  - fix
  - qa
  - finalize
  - watch
  - ticket
"""


class RunProfileTest(HarnessTestCase):
    def validate(self, text):
        path = self.tmp / "run.yaml"
        path.write_text(text)
        return script("run_profile.py", "validate", path)

    def test_validate_rejects_each_bad_line_naming_the_key(self):
        cases = {
            "unknown key": ("deadline: friday\n", None, "deadline"),
            "track outside its set": (None, ("track: medium", "track: huge"), "track"),
            "verify_rounds over 3": (None, ("verify_rounds: 2", "verify_rounds: 4"), "verify_rounds"),
            "inherit role": (None, ("role_builder: personal sonnet high", "role_builder: personal inherit high"), "role_builder"),
            "after_pr outside its set": ("after_pr: deploy-now\n", None, "after_pr"),
            "approved_by outside its set": ("approved_by: robot\n", None, "approved_by"),
            "after_pr_sentence empty": ('after_pr_sentence: ""\n', None, "after_pr_sentence"),
            "merge without his sentence": ("after_pr: merge-when-green\n", None, "after_pr_sentence"),
        }
        for name, (extra, swap, key) in cases.items():
            with self.subTest(case=name):
                text = VALID_RUN + extra if extra else VALID_RUN.replace(*swap)
                proc = self.validate(text)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                problems = proc.stdout.splitlines()
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(f": {key}: ", problems[0])

    def test_validate_accepts_a_valid_file(self):
        proc = self.validate(VALID_RUN)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_every_proposal_validates(self):
        for overrides in ({}, MEDIUM, BIG, dict(BIG, no_precedent=True), {"intent": "investigate"}):
            with self.subTest(signals=overrides):
                proc = script("propose_profile.py", "--signals", json.dumps(dict(BASE_SIGNALS, **overrides)))
                self.assertEqual(proc.returncode, 0, proc.stderr)
                result = self.validate(proc.stdout)
                self.assertEqual(result.returncode, 0, result.stdout)

    def test_judge_approval_refuses_after_pr_other_than_stop(self):
        sentence = 'after_pr_sentence: "merge and deploy when green"\n'
        cases = [
            ("judge", "merge-and-deploy", 1),
            ("judge", "merge-when-green", 1),
            ("judge", "stop", 0),
            ("user", "merge-and-deploy", 0),
        ]
        for approved_by, after_pr, code in cases:
            with self.subTest(approved_by=approved_by, after_pr=after_pr):
                proc = self.validate(VALID_RUN + f"approved_by: {approved_by}\nafter_pr: {after_pr}\n" + sentence)
                self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
                if code:
                    problems = proc.stdout.splitlines()
                    self.assertEqual(len(problems), 1, problems)
                    self.assertIn(": after_pr: ", problems[0])
        # The proposal holds the same line: a judge with a merge is refused there too, naming `after_pr`.
        proc = script("propose_profile.py", "--signals", json.dumps(BASE_SIGNALS), "--answer", "approved_by=judge",
                      "--answer", "after_pr=merge-and-deploy", "--answer", "after_pr_sentence=merge and deploy")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("after_pr", proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_missing_key_and_chain_out_of_order_are_invalid(self):
        proc = self.validate(VALID_RUN.replace("qa: browser-local\n", ""))
        self.assertEqual(proc.returncode, 1)
        self.assertIn(": qa: missing key", proc.stdout)
        proc = self.validate(VALID_RUN.replace("  - build\n  - verify\n", "  - verify\n  - build\n"))
        self.assertEqual(proc.returncode, 1)
        self.assertIn(": chain: ", proc.stdout)


class SkillProse(unittest.TestCase):
    def assertSentence(self, *patterns):
        """Some one sentence of the skill holds every pattern."""
        return assert_skill_sentence(self, SKILL.read_text(encoding="utf-8"), *patterns)


class KickoffSkillTest(SkillProse):
    def test_medium_big_and_urgent_ask_one_screen_of_three_questions_at_most(self):
        self.assertSentence(r"medium, big or urgent track", r"one question screen", r"at most three questions")
        self.assertSentence(r"recommended option", r"proposed value")
        self.assertSentence(r"each option", r"consequence")

    def test_kickoff_screen_asks_track_optional_and_after_pr_only(self):
        screen = step_text(3)
        # What the screen asks: the track (with `urgent`), the optional steps, and `after_pr`.
        assert_skill_sentence(self, screen, r"one question screen", r"`track`", r"`urgent`", r"`optional`", r"`after_pr`")
        # Never mode or workspace: said once, and no sentence of the screen asks either.
        assert_skill_sentence(self, screen, r"never asks?", r"`mode`", r"`workspace`")
        for sentence in sentences(screen):
            if re.search(r"\bask", sentence, re.I) and re.search(r"`(mode|workspace)`", sentence):
                with self.subTest(sentence=sentence):
                    self.assertRegex(sentence, r"(?i)\bnever\b")
        self.assertNotRegex(screen, r"`builder_role` when none is")
        # The one-line summary says the run is plan, then build.
        assert_skill_sentence(self, screen, r"one-line summary", r'"plan, then build"')

    def test_after_pr_is_asked_on_every_track_before_the_build(self):
        screen = step_text(3)
        assert_skill_sentence(self, screen, r"`after_pr`", r"every track", r"small", r"urgent", r"before the build")
        # The small track, which asked nothing, now asks that one question and only it.
        assert_skill_sentence(self, screen, r"small track", r"only the `after_pr` question")
        self.assertNotRegex(SKILL.read_text(encoding="utf-8"), r"(?i)small track[^.]*ask no question")
        # The proposal carries the question's recommended value on every track: stop at the open PR.
        for track in ANSWERED_TRACKS:
            with self.subTest(track=track):
                proc = script("propose_profile.py", "--signals", json.dumps(BASE_SIGNALS), "--answer", f"track={track}")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(parse(proc.stdout)["after_pr"], "stop")

    def test_writes_the_profile_and_gates_on_validate(self):
        self.assertSentence(r"screen is answered|answers? (on|of) the screen", r"writes? the run profile")
        self.assertSentence(r"no stage", r"`run_profile\.py validate[^`]*`", r"exits? `?0`?")

    def test_signals_are_filled_never_a_default_decided_here(self):
        self.assertSentence(r"never decides? a (default|value)", r"propose_profile\.py")


if __name__ == "__main__":
    unittest.main()

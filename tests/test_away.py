"""Away mode (S4): `harness away` sets a machine-wide flag with an expiry (door 4), and while it is on
the kickoff asks no question dialog: `away.py` takes the recommended option or a judge's choice and
logs it in `decisions.md`, a judge approves a ready plan, and the developer gets one list when back."""

import os
import re
import sys
from datetime import datetime, timedelta, timezone

from helpers import HarnessTestCase
from test_kickoff_profile import SCRIPTS, SKILL, VALID_RUN, assert_skill_sentence, script

ISO_Z = "%Y-%m-%dT%H:%M:%SZ"


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def run_common():
    """The kickoff's shared module, imported the way `bin/harness` and `prod-write` import it."""
    sys.dont_write_bytecode = True
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    import run_common as module  # noqa: PLC0415

    return module


class AwayCase(HarnessTestCase):
    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        self.env["XDG_STATE_HOME"] = str(self.state)
        self.env["TZ"] = "UTC"
        self.flag = self.state / "cdv-harness" / "away"

    def away(self, *args, tz=None):
        env = dict(self.env, TZ=tz) if tz else None
        return self.harness("away", *args, env=env)

    def away_ok(self, *args, tz=None):
        proc = self.away(*args, tz=tz)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc.stdout.strip()

    def set_flag(self, expiry):
        self.flag.parent.mkdir(parents=True, exist_ok=True)
        self.flag.write_text(expiry.strftime(ISO_Z) + "\n", encoding="utf-8")


class HarnessAwayTest(AwayCase):
    def test_away_until_sets_and_expires_the_flag(self):
        # No flag file: off.
        self.assertFalse(self.flag.exists())
        self.assertEqual(self.away_ok("status"), "away: off")

        # An ISO time: the flag holds that expiry as one UTC line, and status prints on with it.
        expiry = (utc_now() + timedelta(days=400)).replace(hour=8, minute=0, second=0)
        line = self.away_ok("on", "--until", expiry.strftime("%Y-%m-%dT%H:%M"))
        self.assertEqual(self.flag.read_text(encoding="utf-8"), expiry.strftime(ISO_Z) + "\n")
        for out in (line, self.away_ok("status")):
            self.assertTrue(out.startswith("away: on until " + expiry.strftime(ISO_Z)), out)

        # Past that expiry the flag is off: the shared check and the command both say so.
        common = run_common()
        self.assertEqual(common.away_until(now=expiry - timedelta(seconds=1), path=self.flag), expiry)
        self.assertIsNone(common.away_until(now=expiry, path=self.flag))
        self.assertIsNone(common.away_until(now=expiry + timedelta(seconds=1), path=self.flag))
        self.set_flag(utc_now() - timedelta(minutes=1))  # the clock passed the expiry
        self.assertTrue(self.away_ok("status").startswith("away: off"))

        # `+8h`: now plus eight hours.
        before = utc_now()
        self.away_ok("on", "--until", "+8h")
        after = utc_now()
        stored = datetime.strptime(self.flag.read_text(encoding="utf-8").strip(), ISO_Z).replace(tzinfo=timezone.utc)
        self.assertGreaterEqual(stored, before + timedelta(hours=8) - timedelta(seconds=1))
        self.assertLessEqual(stored, after + timedelta(hours=8))
        self.assertEqual(common.away_until(now=before, path=self.flag), stored)

        # `off` removes the flag.
        self.assertEqual(self.away_ok("off"), "away: off")
        self.assertFalse(self.flag.exists())
        self.assertEqual(self.away_ok("status"), "away: off")

    def test_away_time_without_offset_is_the_machine_clock(self):
        # A machine three hours behind UTC: 08:00 on its clock is 11:00 UTC in the flag.
        day = (utc_now() + timedelta(days=30)).strftime("%Y-%m-%d")
        self.away_ok("on", "--until", f"{day}T08:00", tz="XXX3")
        self.assertEqual(self.flag.read_text(encoding="utf-8"), f"{day}T11:00:00Z\n")
        # An explicit offset or `Z` is taken as written.
        self.away_ok("on", "--until", f"{day}T08:00Z", tz="XXX3")
        self.assertEqual(self.flag.read_text(encoding="utf-8"), f"{day}T08:00:00Z\n")
        self.away_ok("on", "--until", f"{day}T08:00+01:00", tz="XXX3")
        self.assertEqual(self.flag.read_text(encoding="utf-8"), f"{day}T07:00:00Z\n")

    def test_away_past_or_bad_time_exits_2(self):
        past = (utc_now() - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
        for until in ("yesterday", past, "+0h", "+h", "8h", "2026-13-40T08:00", ""):
            with self.subTest(until=until):
                proc = self.away("on", "--until", until)
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertFalse(self.flag.exists(), "a refused time wrote a flag")
                self.assertIn("--until", proc.stderr)
        # A refused time leaves a flag already set as it was.
        later = utc_now() + timedelta(days=2)
        self.set_flag(later)
        proc = self.away("on", "--until", "yesterday")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(self.flag.read_text(encoding="utf-8"), later.strftime(ISO_Z) + "\n")
        # `on` needs a time.
        self.assertEqual(self.away("on").returncode, 2)

    def test_unreadable_flag_is_reported_and_left_to_the_caller(self):
        self.flag.parent.mkdir(parents=True)
        self.flag.write_text("soon\n", encoding="utf-8")
        out = self.away_ok("status")
        self.assertTrue(out.startswith("away: off"), out)
        self.assertIn("no ISO time", out)
        common = run_common()
        with self.assertRaises(common.ScriptError) as raised:
            common.away_until(path=self.flag)
        self.assertEqual(raised.exception.code, common.REFUSED)


class AwayRunCase(AwayCase):
    """A repository with a run profile and the flag under the test's state folder."""

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        self.run_path = self.repo / ".specs" / "features" / "invoice-export" / "run.yaml"
        self.run_path.parent.mkdir(parents=True)
        self.run_path.write_text(VALID_RUN, encoding="utf-8")
        self.decisions = self.run_path.parent / "decisions.md"

    def go_away(self):
        self.away_ok("on", "--until", "+8h")

    def come_back(self):
        self.away_ok("off")

    def kickoff(self, name, *args):
        return script(name, "--root", self.repo, *args, env=self.env)

    def away_py(self, *args):
        return self.kickoff("away.py", *args)

    def decide(self, *args):
        return self.away_py("decide", *args)

    def logged(self):
        return self.decisions.read_text(encoding="utf-8") if self.decisions.exists() else ""


class AwayDecisionTest(AwayRunCase):
    def test_away_takes_the_recommended_option_and_logs_it(self):
        question = ["--question", "Which track?", "--option", "medium", "--option", "big"]

        # The developer is here: nothing is taken, the question goes to the dialog.
        here = self.decide(*question, "--recommended", "medium")
        self.assertEqual(here.returncode, 3, here.stdout + here.stderr)
        self.assertIn("question dialog", here.stdout + here.stderr)
        self.assertEqual(self.logged(), "")

        # Away: the recommended option is taken and appended to decisions.md of the run folder.
        self.go_away()
        taken = self.decide(*question, "--recommended", "medium")
        self.assertEqual(taken.returncode, 0, taken.stdout + taken.stderr)
        self.assertIn("medium", taken.stdout)
        entry = [line for line in self.logged().splitlines() if line.startswith("- D1 ")]
        self.assertEqual(len(entry), 1, self.logged())
        self.assertIn("Which track?", entry[0])
        self.assertIn("taken: medium", entry[0])
        self.assertIn("by: the recommended option", entry[0])

        # A second decision is appended, the first one kept.
        self.assertEqual(self.decide("--question", "QA?", "--option", "none", "--recommended", "none").returncode, 0)
        self.assertEqual(len(re.findall(r"^- D\d+ ", self.logged(), re.M)), 2)

        # A recommendation outside the options is refused, nothing logged.
        before = self.logged()
        self.assertEqual(self.decide(*question, "--recommended", "small").returncode, 2)
        self.assertEqual(self.logged(), before)

        # Before the run profile exists (the screen), `--folder` names the work folder.
        folder = self.tmp / "RUN-other"
        self.assertEqual(self.decide("--folder", folder, *question, "--recommended", "big").returncode, 0)
        self.assertIn("taken: big", (folder / "decisions.md").read_text(encoding="utf-8"))

        # The kickoff runs it before every question dialog, the screen included.
        assert_skill_sentence(self, SKILL.read_text(encoding="utf-8"),
                              r"before (every|any) question dialog", r"away\.py decide", r"screen")
        assert_skill_sentence(self, SKILL.read_text(encoding="utf-8"),
                              r"away", r"no (question )?dialog", r"recommended option", r"decisions\.md")

    def test_away_decision_without_a_recommendation_goes_to_a_judge(self):
        self.go_away()
        question = ["--question", "Keep the old export?", "--option", "keep", "--option", "drop"]

        # No recommended option: nothing is taken, the script asks for a judge child.
        asked = self.decide(*question)
        self.assertEqual(asked.returncode, 2, asked.stdout + asked.stderr)
        self.assertIn("judge", asked.stdout + asked.stderr)
        self.assertEqual(self.logged(), "")

        # A choice with no judge, or outside the options, is refused.
        self.assertEqual(self.decide(*question, "--chosen", "keep").returncode, 2)
        self.assertEqual(self.decide(*question, "--chosen", "maybe", "--judge", "judge-1").returncode, 2)
        self.assertEqual(self.logged(), "")

        # The judge's choice is taken and logged with the judge named.
        decided = self.decide(*question, "--chosen", "drop", "--judge", "judge-1")
        self.assertEqual(decided.returncode, 0, decided.stdout + decided.stderr)
        entry = [line for line in self.logged().splitlines() if line.startswith("- D1 ")]
        self.assertEqual(len(entry), 1, self.logged())
        self.assertIn("taken: drop", entry[0])
        self.assertIn("by: judge judge-1", entry[0])

        assert_skill_sentence(self, SKILL.read_text(encoding="utf-8"),
                              r"no recommended option", r"judge child", r"--chosen", r"--judge")

    def test_away_plan_is_approved_by_a_judge_and_recorded(self):
        merging = VALID_RUN.replace(
            "role_builder:", 'after_pr: merge-and-deploy\nafter_pr_sentence: "ship it"\nrole_builder:'
        )
        self.run_path.write_text(merging, encoding="utf-8")

        # The developer is here: the plan approval is theirs, the profile stays as it was.
        here = self.away_py("approve-plan", "--judge", "judge-2")
        self.assertEqual(here.returncode, 3, here.stdout + here.stderr)
        self.assertEqual(self.run_path.read_text(encoding="utf-8"), merging)

        # Away: the judge's approval is recorded, the run stops at the open pull request.
        self.go_away()
        approved = self.away_py("approve-plan", "--judge", "judge-2")
        self.assertEqual(approved.returncode, 0, approved.stdout + approved.stderr)
        text = self.run_path.read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^approved_by: judge$")
        self.assertRegex(text, r"(?m)^after_pr: stop$")
        self.assertNotIn("after_pr_sentence", text)
        self.assertIn("role_builder: personal sonnet high", text)
        self.assertIn("  - plan-approval", text)
        valid = script("run_profile.py", "validate", self.run_path, env=self.env)
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
        log = self.logged()
        self.assertIn("judge judge-2", log)
        self.assertIn("merge-and-deploy", log)  # what the judge's approval set aside, for the back list

        # And the build starts on that profile.
        for stage in ("grilling", "plan"):
            for command in ("start", "done"):
                proc = self.kickoff("run_status.py", command, stage)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        build = self.kickoff("run_status.py", "start", "build", "--child", "builder-1")
        self.assertEqual(build.returncode, 0, build.stdout + build.stderr)

        assert_skill_sentence(self, SKILL.read_text(encoding="utf-8"),
                              r"away", r"plan-approval", r"judge child", r"away\.py approve-plan")
        assert_skill_sentence(self, SKILL.read_text(encoding="utf-8"),
                              r"approve-plan", r"approved_by: judge", r"start(s)? the build")

    def test_back_from_away_gets_one_list_of_logged_decisions(self):
        self.go_away()
        for question, option in (("Which track?", "medium"), ("QA?", "browser-local")):
            proc = self.decide("--question", question, "--option", option, "--recommended", option)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        # Still away: no list yet.
        early = self.away_py("back")
        self.assertEqual(early.returncode, 3, early.stdout + early.stderr)
        self.assertIn("still away", early.stdout + early.stderr)

        # Back: one list holding every logged decision.
        self.come_back()
        back = self.away_py("back")
        self.assertEqual(back.returncode, 0, back.stdout + back.stderr)
        listed = [line for line in back.stdout.splitlines() if line.startswith("- D")]
        self.assertEqual(len(listed), 2, back.stdout)
        self.assertIn("Which track?", listed[0])
        self.assertIn("QA?", listed[1])

        # The list is given once: the next turn has nothing new.
        again = self.away_py("back")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual([line for line in again.stdout.splitlines() if line.startswith("- D")], [])

        # A later absence lists only its own decisions.
        self.go_away()
        self.assertEqual(self.decide("--question", "Rename?", "--option", "no", "--recommended", "no").returncode, 0)
        self.come_back()
        later = [line for line in self.away_py("back").stdout.splitlines() if line.startswith("- D")]
        self.assertEqual(len(later), 1, later)
        self.assertIn("Rename?", later[0])

        assert_skill_sentence(self, SKILL.read_text(encoding="utf-8"),
                              r"away\.py back", r"orchestrator turn", r"one list")


class AwayFlagHelperTest(AwayCase):
    def test_flag_lives_in_the_state_folder(self):
        common = run_common()
        old = os.environ.get("XDG_STATE_HOME")
        os.environ["XDG_STATE_HOME"] = str(self.state)
        try:
            self.assertEqual(common.away_path(), self.flag)
            self.assertIsNone(common.away_until())
            expiry = utc_now() + timedelta(hours=1)
            self.set_flag(expiry)
            self.assertEqual(common.away_until(), expiry)
        finally:
            if old is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = old


if __name__ == "__main__":
    import unittest

    unittest.main()

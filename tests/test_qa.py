"""cdv-qa: the agent tests in the browser, records each step with qa_report.py, keeps the external
test records it creates in qa_manifest.py, and the skill says how (S4, C88). The browser it drives
and the screenshot gallery the run stops on (S7: C51-C53)."""

import json
import re
import shutil
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from helpers import REPO_ROOT, SCHEMA, HarnessTestCase
from test_kickoff_profile import SKILL as KICKOFF_SKILL
from test_kickoff_profile import assert_skill_sentence, sentences
from test_run_chain import section_text

SCRIPTS = REPO_ROOT / "skills" / "cdv-qa" / "scripts"
SKILL = REPO_ROOT / "skills" / "cdv-qa" / "SKILL.md"
STEP_FIELDS = ["what", "expected", "result", "screenshot"]
RECORD_FIELDS = ["system", "type", "id"]


def script(name, *args, cwd=None, env=None):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        cwd=str(cwd) if cwd else None,
        env=env,
    )


def schema_key(name):
    """The block of one variable of profile.schema.yaml, up to the next variable."""
    text = SCHEMA.read_text(encoding="utf-8")
    match = re.search(rf"^  {re.escape(name)}:\n((?:    .*\n)+)", text, re.M)
    return match.group(1) if match else ""


class RunFolderCase(HarnessTestCase):
    """A repository with one run profile and no plan, so the work folder is RUN-invoice-export/."""

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "repo"
        self.root.mkdir()
        (self.root / "RUN-invoice-export.yaml").write_text("schema: 1\nfeature: invoice-export\n")
        self.shots = self.root / "RUN-invoice-export" / "shots"
        self.shots.mkdir(parents=True)

    def shot(self, name):
        path = self.shots / name
        path.write_bytes(b"\x89PNG fake")
        return path.relative_to(self.root).as_posix()


class QaReportTest(RunFolderCase):
    def step(self, **fields):
        values = {
            "what": "Open the invoice list",
            "expected": "The export button shows",
            "result": "pass",
            "screenshot": self.shot("step-1.png"),
        }
        values.update(fields)
        args = []
        for key, value in values.items():
            if value is not None:
                args += [f"--{key}", value]
        return script("qa_report.py", "add", "--root", self.root, *args)

    def test_add_requires_each_field_and_names_the_missing_one(self):
        for field in STEP_FIELDS:
            with self.subTest(missing=field):
                proc = self.step(**{field: None})
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn(field, proc.stderr)
        self.assertEqual(script("qa_report.py", "render", "--root", self.root).stdout, "")

    def test_add_accepts_only_pass_or_fail(self):
        proc = self.step(result="maybe")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("result", proc.stderr)
        for result in ("pass", "fail"):
            with self.subTest(result=result):
                self.assertEqual(self.step(result=result).returncode, 0)

    def test_render_prints_one_line_per_step_in_order_with_an_image_link(self):
        first = self.shot("list.png")
        second = self.shot("export.png")
        self.assertEqual(self.step(what="Open the invoice list", expected="Twelve rows", result="pass", screenshot=first).returncode, 0)
        self.assertEqual(
            self.step(what="Click Export", expected="A CSV downloads", result="fail", screenshot=second).returncode, 0
        )
        proc = script("qa_report.py", "render", "--root", self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 2, proc.stdout)
        for line, (what, expected, result, path) in zip(
            lines,
            [("Open the invoice list", "Twelve rows", "pass", first), ("Click Export", "A CSV downloads", "fail", second)],
        ):
            self.assertIn(what, line)
            self.assertIn(expected, line)
            self.assertRegex(line, rf"\b{result}\b")
            self.assertRegex(line, r"!\[[^\]]*\]\(" + re.escape(path) + r"\)")

    def test_render_encodes_a_screenshot_path_with_a_space_or_a_parenthesis(self):
        spaced = self.shot("Screenshot 2026-11-16 at 10.00.00.png")
        paren = self.shot("step (2).png")
        self.assertEqual(self.step(what="Open the list", screenshot=spaced).returncode, 0)
        self.assertEqual(self.step(what="Click Export", screenshot=paren).returncode, 0)
        proc = script("qa_report.py", "render", "--root", self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        first, second = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertTrue(
            first.endswith("![step 1](RUN-invoice-export/shots/Screenshot%202026-11-16%20at%2010.00.00.png)"), first
        )
        self.assertTrue(second.endswith("![step 2](RUN-invoice-export/shots/step%20%282%29.png)"), second)

    def test_add_refuses_a_screenshot_that_does_not_exist(self):
        proc = self.step(screenshot="RUN-invoice-export/shots/missing.png")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("screenshot", proc.stderr)

    def test_no_run_profile_and_no_dir_exits_2(self):
        bare = self.tmp / "bare"
        bare.mkdir()
        proc = script("qa_report.py", "render", "--root", bare)
        self.assertEqual(proc.returncode, 2)

    def test_dir_names_the_work_folder(self):
        folder = self.tmp / "elsewhere"
        shot = self.shot("dir.png")
        args = ["--what", "Open", "--expected", "Opens", "--result", "pass", "--screenshot", shot]
        self.assertEqual(script("qa_report.py", "add", "--root", self.root, "--dir", folder, *args).returncode, 0)
        self.assertTrue(any(folder.iterdir()))
        self.assertIn("Open", script("qa_report.py", "render", "--root", self.root, "--dir", folder).stdout)


# A fake cdv-notion client: `upload <file>` prints what the real one prints, with an id that counts
# the uploads, or refuses a file named in $FAKE_REFUSED. Every call is appended to $FAKE_LOG.
FAKE_NOTION = """import os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(" ".join([args[0]] + [os.path.basename(a) for a in args[1:]]) + "\\n")
name = os.path.basename(args[1])
if name in os.environ.get("FAKE_REFUSED", "").split(","):
    print("![" + name + "](file-upload://00000000-0000-4000-8000-999999999999)")  # made, never sent
    print("warning: one try failed", file=sys.stderr)
    sys.exit("Notion refused " + name + ": 400 the file is not an image")
count = len(open(os.environ["FAKE_LOG"]).read().splitlines())
print("uploaded " + name + " (uploaded): within one hour, put this line in a body")
print("![" + name + "](file-upload://00000000-0000-4000-8000-%012d)" % count)
print("or as a files property: --set 'Files=file-upload://00000000-0000-4000-8000-%012d'" % count)
"""
UPLOAD = "file-upload://00000000-0000-4000-8000-{:012d}"


class QaUploadTest(RunFolderCase):
    """`qa_report.py upload` run from a copy of the skills tree whose Notion client is the fake above:
    nothing reaches Notion (criteria 32 and 33 of the usage review release)."""

    def setUp(self):
        super().setUp()
        tree = self.tmp / "skills"
        for skill in ("cdv-qa", "cdv-kickoff"):
            shutil.copytree(REPO_ROOT / "skills" / skill / "scripts", tree / skill / "scripts")
        self.client = tree / "cdv-notion" / "scripts" / "notion"
        self.client.parent.mkdir(parents=True)
        self.client.write_text(FAKE_NOTION)
        self.script = tree / "cdv-qa" / "scripts" / "qa_report.py"
        self.log = self.tmp / "notion.log"
        self.log.write_text("")

    def report(self, *args, refused=""):
        env = dict(self.env, FAKE_LOG=str(self.log), FAKE_REFUSED=refused)
        return subprocess.run([sys.executable, str(self.script), *[str(a) for a in args], "--root", str(self.root)],
                              capture_output=True, text=True, env=env)

    def step(self, what, result, shot):
        proc = self.report("add", "--what", what, "--expected", "As the plan says", "--result", result,
                           "--screenshot", self.shot(shot))
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def three_steps(self):
        self.step("Open the invoice list", "pass", "1-list.png")
        self.step("Click Export with no month", "fail", "2-no-month.png")
        self.step("Click [Export] for March", "pass", "3-export.png")

    def test_upload_prints_the_passed_steps_in_order_with_the_step_as_caption(self):
        self.three_steps()
        proc = self.report("upload")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "**Telas:**\n\n"
                                      f"![Open the invoice list]({UPLOAD.format(1)})\n\n"
                                      f"![Click \\[Export\\] for March]({UPLOAD.format(2)})\n")
        # The failed step's screenshot is left out: it is never sent.
        self.assertEqual(self.log.read_text().splitlines(), ["upload 1-list.png", "upload 3-export.png"])
        self.assertEqual((self.root / "RUN-invoice-export" / "qa-telas.md").read_text(), proc.stdout)
        # No step at all: the label alone, still exit 0.
        (self.root / "RUN-invoice-export" / "qa-report.json").write_text("[]")
        proc = self.report("upload")
        self.assertEqual((proc.returncode, proc.stdout), (0, "**Telas:**\n"), proc.stderr)

    def test_a_failed_upload_is_listed_with_its_file_name_and_the_run_goes_on(self):
        self.three_steps()
        proc = self.report("upload", refused="1-list.png")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "**Telas:**\n\n"
                                      f"![Click \\[Export\\] for March]({UPLOAD.format(2)})\n\n"
                                      "- 1-list.png: envio falhou - Notion refused 1-list.png: 400 the file is not an image\n")
        # A screenshot that is gone, and a machine with no client: each is a line, never an exit code.
        (self.shots / "3-export.png").unlink()
        proc = self.report("upload")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("- 3-export.png: envio falhou - no file at that path\n", proc.stdout)
        self.assertIn(f"![Open the invoice list]({UPLOAD.format(3)})", proc.stdout)
        self.client.unlink()
        proc = self.report("upload")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "**Telas:**\n\n- 1-list.png: envio falhou - the cdv-notion client is not installed\n"
                                      "- 3-export.png: envio falhou - no file at that path\n")

    def test_the_skills_put_the_screenshots_on_the_card_when_the_qa_stage_ends(self):
        def assert_in(path, *patterns):
            regexes = [re.compile(p, re.I) for p in patterns]
            text = (REPO_ROOT / "skills" / path).read_text(encoding="utf-8")
            self.assertTrue([s for s in sentences(text) if all(r.search(s) for r in regexes)],
                            f"no sentence of {path} holds all of {patterns}")

        assert_in("cdv-qa/SKILL.md", r"`qa` stage ends", r"`qa_report\.py upload`", r"`notion upload`", r"step order", r"caption")
        assert_in("cdv-qa/SKILL.md", r"upload fails", r"file name", r"failure", r"exits `0`", r"run goes on")
        assert_in("cdv-qa/SKILL.md", r"failed step's screenshot", r"not uploaded")
        assert_in("cdv-notion-ticket/SKILL.md", r"`qa` stage", r"`qa_report\.py upload`", r"under `Telas:`",
                  r"step order", r"caption")
        assert_in("cdv-notion-ticket/SKILL.md", r"envio falhou", r"stays on the card", r"run goes on")
        assert_in("cdv-kickoff/SKILL.md", r"`qa` stage ends", r"`qa_report\.py upload`", r"`cdv-notion-ticket`",
                  r"`Telas:`")


class QaManifestTest(RunFolderCase):
    def manifest(self, *args):
        return script("qa_manifest.py", *args, "--root", self.root)

    def test_pending_lists_only_records_not_done(self):
        self.assertEqual(self.manifest("add", "--system", "crm", "--type", "deal", "--id", "9001").returncode, 0)
        self.assertEqual(self.manifest("add", "--system", "crm", "--type", "contact", "--id", "9002").returncode, 0)
        self.assertEqual(self.manifest("done", "--system", "crm", "--type", "deal", "--id", "9001").returncode, 0)
        proc = self.manifest("pending")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, proc.stdout)
        self.assertIn("9002", lines[0])
        self.assertIn("contact", lines[0])
        self.assertIn("crm", lines[0])
        self.assertNotIn("9001", proc.stdout)

    def test_pending_with_nothing_added_prints_nothing(self):
        proc = self.manifest("pending")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_add_requires_system_type_and_id(self):
        values = {"system": "crm", "type": "deal", "id": "9001"}
        for field in RECORD_FIELDS:
            with self.subTest(missing=field):
                args = []
                for key, value in values.items():
                    if key != field:
                        args += [f"--{key}", value]
                proc = self.manifest("add", *args)
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn(field, proc.stderr)
        self.assertEqual(self.manifest("pending").stdout, "")

    def test_the_real_id_replaces_the_name_registered_before_creation(self):
        name = "QA-TEST invoice deal"
        self.assertEqual(self.manifest("add", "--system", "crm", "--type", "deal", "--id", name).returncode, 0)
        self.assertEqual(
            self.manifest("add", "--system", "crm", "--type", "deal", "--id", "9001", "--name", name).returncode, 0
        )
        lines = self.manifest("pending").stdout.splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("9001", lines[0])
        self.assertEqual(self.manifest("done", "--system", "crm", "--type", "deal", "--id", "9001").returncode, 0)
        self.assertEqual(self.manifest("pending").stdout, "")

    def test_done_of_an_unknown_record_exits_2(self):
        proc = self.manifest("done", "--system", "crm", "--type", "deal", "--id", "404")
        self.assertEqual(proc.returncode, 2)


class GalleryTest(RunFolderCase):
    """The screenshot gallery the run stops on before the pull request (D17)."""

    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        self.env["XDG_STATE_HOME"] = str(self.state)
        self.folder = self.root / "RUN-invoice-export"
        for what, name in (("Open the invoice list", "list.png"), ("Export the month", "export.png")):
            proc = script(
                "qa_report.py", "add", "--root", self.root, "--what", what, "--expected", "it shows",
                "--result", "pass", "--screenshot", self.shot(name), env=self.env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def signals(self, **values):
        signals = {"feature": "invoice-export", "new_screen": False, "changes_existing_screen": False}
        signals.update(values)
        (self.folder / "signals.json").write_text(json.dumps(signals))

    def away(self, hours):
        flag = self.state / "cdv-harness" / "away"
        flag.parent.mkdir(parents=True, exist_ok=True)
        until = datetime.now(timezone.utc) + timedelta(hours=hours)
        flag.write_text(until.strftime("%Y-%m-%dT%H:%M:%SZ") + "\n")

    def gallery(self, *args):
        return script("qa_gallery.py", *args, "--root", self.root, env=self.env)

    def test_changed_screen_shows_the_gallery_and_waits_once(self):
        # No screen changed: the gallery is written for the card, and the run does not stop.
        self.signals()
        quiet = self.gallery("show")
        self.assertEqual(quiet.returncode, 3, quiet.stdout + quiet.stderr)
        self.assertIn("no screen changed", quiet.stdout)
        self.assertEqual(self.gallery("ready").returncode, 0)

        # A changed screen with the flag off: show the gallery and wait for one answer before the PR.
        for signal in ("changes_existing_screen", "new_screen"):
            with self.subTest(signal=signal):
                self.signals(**{signal: True})
                show = self.gallery("show")
                self.assertEqual(show.returncode, 0, show.stdout + show.stderr)
                self.assertRegex(show.stdout, r"(?i)wait for one answer before the pull request")
                page = (self.folder / "gallery.html").read_text()
                for name, what in (("list.png", "Open the invoice list"), ("export.png", "Export the month")):
                    self.assertIn(f'src="shots/{name}"', page)
                    self.assertIn(what, page)
                waiting = self.gallery("ready")
                self.assertEqual(waiting.returncode, 3, waiting.stdout + waiting.stderr)
                self.assertIn("answer", waiting.stderr)
                fine = self.gallery("answer", "--fine")
                self.assertEqual(fine.returncode, 0, fine.stdout + fine.stderr)
                self.assertEqual(self.gallery("ready").returncode, 0)
                # One answer: a second one, with no gallery shown again, is refused.
                again = self.gallery("answer", "--fine")
                self.assertEqual(again.returncode, 3, again.stdout + again.stderr)

        # An answer naming a problem goes to a fixer and a re-shot; the PR waits for the new gallery.
        self.signals(changes_existing_screen=True)
        self.assertEqual(self.gallery("show").returncode, 0)
        problem = self.gallery("answer", "--problem", "The export button overlaps the total")
        self.assertEqual(problem.returncode, 1, problem.stdout + problem.stderr)
        self.assertRegex(problem.stdout, r"(?i)fixer")
        self.assertRegex(problem.stdout, r"(?i)re-shot")
        self.assertIn("The export button overlaps the total", problem.stdout)
        blocked = self.gallery("ready")
        self.assertEqual(blocked.returncode, 3, blocked.stdout + blocked.stderr)
        self.assertRegex(blocked.stderr, r"(?i)re-shot")
        record = json.loads((self.folder / "gallery.json").read_text())
        self.assertEqual(record["state"], "problem")
        self.assertEqual(record["answers"][-1]["answer"], "The export button overlaps the total")
        self.assertIs(record["answers"][-1]["problem"], True)
        self.assertEqual(self.gallery("show").returncode, 0)
        self.assertEqual(self.gallery("answer", "--fine").returncode, 0)
        self.assertEqual(self.gallery("ready").returncode, 0)

        # A gallery never shown is not ready; a bad answer exits 2.
        (self.folder / "gallery.json").unlink()
        self.assertEqual(self.gallery("ready").returncode, 3)
        self.assertEqual(self.gallery("show").returncode, 0)
        self.assertEqual(self.gallery("answer").returncode, 2)
        self.assertEqual(self.gallery("answer", "--problem", "  ").returncode, 2)

        # The kickoff runs it after the QA, shows the stop on the status page, and holds the PR on it.
        step6 = section_text("Step 6 - Run the chain", KICKOFF_SKILL)
        assert_skill_sentence(
            self, step6, r"`qa_gallery\.py show`", r"exits? `0`", r"gallery", r"wait for one answer",
            r"before the pull request", r"`run_status\.py[^`]*--waiting",
        )
        assert_skill_sentence(self, step6, r"`qa_gallery\.py answer --problem", r"fixer", r"re-shot", r"`qa_gallery\.py show`")
        assert_skill_sentence(self, step6, r"`qa_gallery\.py ready`", r"`finalize`", r"exits? `0`")

    def test_away_does_not_stop_on_the_gallery(self):
        self.signals(changes_existing_screen=True)
        self.away(hours=4)
        show = self.gallery("show")
        self.assertEqual(show.returncode, 3, show.stdout + show.stderr)
        self.assertRegex(show.stdout, r"(?i)away")
        self.assertTrue((self.folder / "gallery.html").is_file())
        ready = self.gallery("ready")
        self.assertEqual(ready.returncode, 0, ready.stdout + ready.stderr)
        # The gallery that was not shown is on the list the developer gets when back.
        decisions = (self.folder / "decisions.md").read_text()
        self.assertRegex(decisions, r"(?m)^- D1 .*gallery.*by: away")
        # The flag past: the run stops on the gallery again.
        self.away(hours=-1)
        self.assertEqual(self.gallery("show").returncode, 0)
        # A flag that holds no time is treated as here: the run stops.
        (self.state / "cdv-harness" / "away").write_text("soon\n")
        self.assertEqual(self.gallery("show").returncode, 0)

        away = section_text("While the developer is away", KICKOFF_SKILL)
        assert_skill_sentence(self, away, r"gallery", r"no stop|does not stop", r"`qa_gallery\.py show`", r"exits? `3`")


class QaSkillTest(unittest.TestCase):
    def assertSentence(self, *patterns):
        regexes = [re.compile(p, re.I) for p in patterns]
        found = [s for s in sentences(SKILL.read_text(encoding="utf-8")) if all(r.search(s) for r in regexes)]
        self.assertTrue(found, f"no sentence of cdv-qa/SKILL.md holds all of {patterns}")
        return found

    def test_qa_drives_the_browser_and_reports_through_qa_report(self):
        self.assertSentence(r"\bdrives? the browser\b", r"yourself|itself", r"never (asks?|hands?|tells?) the developer")
        self.assertSentence(r"\bevery step\b", r"`qa_report\.py add[^`]*`")
        self.assertSentence(r"output of `qa_report\.py render`", r"final report")

    def test_external_records_are_registered_marked_and_deleted(self):
        self.assertSentence(
            r"`qa: browser-external-test-records`",
            r"register",
            r"`qa_manifest\.py add[^`]*`",
            r"before (you )?creat(e|ing) it",
        )
        self.assertSentence(r"\bnamed?\b", r"`?profile\.qa_test_marker`?", r"record")
        self.assertSentence(r"delete every pending record", r"\bend\b", r"`qa_manifest\.py pending`")

    def test_undeletable_record_is_listed_with_system_type_and_id(self):
        self.assertSentence(r"cannot be deleted", r"final report", r"\bsystem\b", r"\btype\b", r"\bid\b")

    def test_external_change_names_automations_and_stops_before_a_person(self):
        self.assertSentence(
            r"changes? an external record",
            r"name the automations",
            r"trigger",
            r"a person or a live automation",
            r"stop and ask",
        )

    def test_step_by_step_hands_each_step_to_the_developer(self):
        self.assertSentence(r"`step-by-step`", r"hand each step to the developer", r"record (their|the developer's) answer as the result")

    def test_worktree_starts_the_side_stack_or_asks_to_bring_the_branch(self):
        self.assertSentence(r"`workspace: worktree`", r"start `profile\.qa_stack_script`")
        self.assertSentence(r"final report", r"address", r"login link")
        self.assertSentence(
            r"`profile\.qa_stack_script` is `none`|that key is `none`", r"ask", r"bring the branch to the main checkout"
        )
        self.assertNotIn("qa_side_stack_script", SKILL.read_text(encoding="utf-8"))
        self.assertRegex(schema_key("qa_stack_script"), r"required: false[\s\S]*`none`")

    def test_qa_drives_the_browser_through_qa_browser_cmd(self):
        self.assertSentence(r"`profile\.qa_browser_cmd`", r"no window", r"1440×900", r"drive")
        self.assertSentence(r"developer's own Chrome", r"only when the developer asks to watch")
        self.assertSentence(r"`profile\.qa_browser_cmd` is `none`", r"1440×900", r"final report")
        # The command is the repository's: the schema declares the key, optional with `none`, and the
        # core ships no browser of its own (door 7).
        block = schema_key("qa_browser_cmd")
        self.assertRegex(block, r"required: false")
        self.assertRegex(block, r"no window")
        self.assertRegex(block, r"default `none`")
        shipped = [p.relative_to(REPO_ROOT).as_posix() for p in REPO_ROOT.rglob("*")
                   if p.is_file() and ".git" not in p.parts and p.suffix in (".js", ".mjs", ".ts")]
        self.assertEqual(shipped, [])
        for path in SCRIPTS.glob("*.py"):
            self.assertNotRegex(path.read_text(encoding="utf-8"), r"(?i)import (playwright|selenium|pyppeteer)")


if __name__ == "__main__":
    unittest.main()

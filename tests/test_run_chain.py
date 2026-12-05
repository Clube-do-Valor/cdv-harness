"""The chain runs from the run profile: roles resolve to targets, the status keeps the order and
the caps, the brief carries what a child needs, and the orchestrator text runs the chain (S2)."""

import json
import os
import re
import subprocess
import sys
import unittest

from helpers import REPO_ROOT, HarnessTestCase
from test_kickoff_profile import SCRIPTS, SKILL, VALID_RUN, SkillProse, assert_skill_sentence, script, sentences, step_text

ORDERS_TEMPLATE = REPO_ROOT / "skills" / "cdv-kickoff" / "references" / "standing-orders.md"
GRILLING = REPO_ROOT / "skills" / "cdv-grilling" / "SKILL.md"
ALL_ROLES = ["orchestrator", "builder", "builder_risk", "verifier", "reviewer", "fixer", "qa", "research", "judge"]
HOST_TOOL_KEYS = ["restart_tool", "delegate_tool", "wait_tool", "worktree_tool", "launch_tool"]
# What the developer is never told to do to keep a run going (D36).
ASK_TO_CONTINUE = [r"start a fresh thread", r"say [\"“]?continue[\"”]? here"]


def section_text(title, path=SKILL):
    """The text of the `## <title>` section of a skill, up to the next `## ` heading."""
    text = path.read_text(encoding="utf-8")
    match = re.search(rf"^## {re.escape(title)}\b.*?(?=^## |\Z)", text, re.M | re.S)
    if not match:
        raise AssertionError(f"{path.name} has no `## {title}` section")
    return match.group(0)


REFERENCES =["module-opt-in.md", "naming-language.md", "production-safety.md", "qa-fixtures.md", "worktree-safe-commands.md"]
TIME_RE = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
ROLE_PROFILE = """repo_name: app
cmd_test_backend: make test
cmd_format_backend: make format
cmd_static_analysis: make analyse
cmd_test_frontend: none
delegate_tool: mcp__orchestrator__delegate_task
role_builder: personal sonnet high
role_verifier: personal opus high
role_judge: work fable high
role_qa: work haiku medium
role_reviewer: nobody opus high
"""
LOCAL_PROFILE = """account_personal: provider-personal-7
account_work: provider-work-3
model_sonnet: vendor-sonnet-9-9
model_opus: vendor-opus-9-9
model_fable: vendor-fable-9-9
"""


class RepoCase(HarnessTestCase):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        (self.repo / ".claude" / "harness").mkdir(parents=True)

    def write_repo_profile(self, text=ROLE_PROFILE, local=LOCAL_PROFILE):
        harness = self.repo / ".claude" / "harness"
        (harness / "profile.yaml").write_text(text)
        if local is not None:
            (harness / "profile.local.yaml").write_text(local)

    def write_run(self, text=VALID_RUN, slug="invoice-export"):
        path = self.repo / ".specs" / "features" / slug / "run.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path


class RoleTargetTest(RepoCase):
    def setUp(self):
        super().setUp()
        self.write_repo_profile()

    def target(self, *args):
        return script("role_target.py", "--root", self.repo, *args)

    def test_role_line_resolves_provider_model_and_effort(self):
        proc = self.target("builder")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        target = json.loads(proc.stdout)
        self.assertEqual(
            (target["provider"], target["model"], target["effort"]), ("provider-personal-7", "vendor-sonnet-9-9", "high")
        )

    def test_each_missing_mapping_exits_2_naming_the_key(self):
        cases = {"fixer": "role_fixer", "reviewer": "account_nobody", "qa": "model_haiku"}
        for role, key in cases.items():
            with self.subTest(role=role):
                proc = self.target(role)
                self.assertEqual(proc.returncode, 2, proc.stdout)
                self.assertIn(key, proc.stderr)
                self.assertEqual(proc.stdout, "")

    def test_fable_needs_named_by_user(self):
        refused = self.target("judge")
        self.assertEqual(refused.returncode, 2, refused.stdout)
        self.assertIn("fable", refused.stderr)
        named = self.target("judge", "--named-by-user")
        self.assertEqual(named.returncode, 0, named.stderr)
        self.assertEqual(json.loads(named.stdout)["model"], "vendor-fable-9-9")

    def test_run_profile_role_line_wins_for_the_run(self):
        run = self.write_run(VALID_RUN.replace("role_builder: personal sonnet high", "role_builder: personal opus max"))
        target = json.loads(self.target("builder", "--run", run).stdout)
        self.assertEqual((target["model"], target["effort"]), ("vendor-opus-9-9", "max"))


class RunStatusTest(RepoCase):
    def setUp(self):
        super().setUp()
        self.run_path = self.write_run()
        self.status_path = self.run_path.parent / "status.json"

    def status(self, *args):
        return script("run_status.py", "--root", self.repo, *args)

    def ok(self, *args):
        proc = self.status(*args)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc

    def walk_to(self, stage):
        """Start and finish every stage before `stage`."""
        for line in self.ok("show").stdout.splitlines():
            name, state = line.split()[:2]
            if name == stage:
                return
            if state == "pending":
                self.ok("start", name)
                self.ok("done", name)

    def shown(self):
        return {line.split()[0]: line for line in self.ok("show").stdout.splitlines()}

    def test_start_out_of_order_exits_3_and_changes_nothing(self):
        self.ok("start", "grilling", "--child", "orchestrator-1")
        self.ok("done", "grilling")
        before = self.status_path.read_bytes()
        for stage in ("build", "review", "grilling"):
            with self.subTest(stage=stage):
                proc = self.status("start", stage)
                self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
                self.assertEqual(self.status_path.read_bytes(), before)

    def test_verify_over_the_cap_exits_3_and_marks_capped(self):
        self.walk_to("verify")
        self.assertEqual(self.status("start", "verify").returncode, 0)
        self.ok("done", "verify")
        self.assertEqual(self.status("start", "verify").returncode, 0)
        self.ok("done", "verify")
        before = self.status_path.read_bytes()
        retried = self.status("retry", "verify")
        self.assertEqual(retried.returncode, 3, retried.stdout + retried.stderr)
        self.assertEqual(self.status_path.read_bytes(), before)
        third = self.status("start", "verify")
        self.assertEqual(third.returncode, 3, third.stdout + third.stderr)
        self.assertEqual(self.shown()["verify"].split()[1], "capped")
        self.ok("start", "review")

    def test_none_and_zero_stages_are_skipped_and_never_start(self):
        text = VALID_RUN.replace("review: bugs-and-regressions", "review: none").replace("verify_rounds: 2", "verify_rounds: 0")
        self.write_run(text)
        self.walk_to("verify")
        shown = self.shown()
        for stage in ("verify", "review", "fix"):
            with self.subTest(stage=stage):
                self.assertEqual(shown[stage].split()[1], "skipped")
                proc = self.status("start", stage)
                self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.ok("start", "qa")

    def test_show_prints_one_line_per_stage_with_state_times_and_child(self):
        self.write_run(VALID_RUN.replace("review: bugs-and-regressions", "review: none").replace("verify_rounds: 2", "verify_rounds: 1"))
        self.walk_to("verify")
        self.ok("start", "verify", "--child", "verifier-7")
        self.assertEqual(self.status("start", "verify").returncode, 3)  # running: no second start
        self.ok("done", "verify")
        self.assertEqual(self.status("start", "verify").returncode, 3)  # one round: capped
        self.ok("start", "fix", "--child", "fixer-1")  # the tlc review's list has a fixer
        self.ok("done", "fix")
        self.ok("start", "qa", "--child", "qa-2")
        lines = self.ok("show").stdout.splitlines()
        self.assertEqual([line.split()[0] for line in lines], [s.strip()[2:] for s in VALID_RUN.split("chain:\n")[1].splitlines()])
        shown = {line.split()[0]: line.split() for line in lines}
        expected = {
            "grilling": "done",
            "verify": "capped",
            "review": "skipped",
            "fix": "done",
            "qa": "running",
            "finalize": "pending",
        }
        for stage, state in expected.items():
            with self.subTest(stage=stage):
                self.assertEqual(shown[stage][1], state)
        self.assertRegex(shown["verify"][2], TIME_RE)
        self.assertRegex(shown["verify"][3], TIME_RE)
        self.assertEqual(shown["verify"][4], "verifier-7")
        self.assertRegex(shown["qa"][2], TIME_RE)
        self.assertEqual((shown["qa"][3], shown["qa"][4]), ("-", "qa-2"))
        self.assertEqual(shown["finalize"][2:5], ["-", "-", "-"])

    def test_third_retry_of_a_stage_exits_3(self):
        self.ok("start", "grilling")
        self.assertEqual(self.status("retry", "grilling", "--child", "resume-1").returncode, 0)
        self.assertEqual(self.status("retry", "grilling", "--child", "resume-2").returncode, 0)
        before = self.status_path.read_bytes()
        third = self.status("retry", "grilling")
        self.assertEqual(third.returncode, 3, third.stdout + third.stderr)
        self.assertEqual(self.status_path.read_bytes(), before)
        self.assertIn("resume-2", self.shown()["grilling"])
        self.ok("done", "grilling")
        self.ok("start", "plan")
        self.ok("done", "plan")
        before = self.status_path.read_bytes()
        for stage in ("plan", "build"):  # done and never retried, and not started yet
            with self.subTest(stage=stage):
                proc = self.status("retry", stage)
                self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
                self.assertEqual(self.status_path.read_bytes(), before)

    def refused(self, *args):
        """The command exits 3 and leaves the status file as it was."""
        before = self.status_path.read_bytes() if self.status_path.exists() else None
        proc = self.status(*args)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.status_path.read_bytes() if self.status_path.exists() else None, before)

    def test_review_starts_while_verify_runs_and_fix_waits_for_both(self):
        self.write_run(VALID_RUN.replace("verify_rounds: 2", "verify_rounds: 1"))
        self.walk_to("verify")
        for first, second in (("verify", "review"), ("review", "verify")):
            with self.subTest(finishes_first=first):
                self.status_path.unlink()
                self.walk_to("verify")
                self.ok("start", "verify", "--child", "verifier-1")
                self.refused("start", "fix")
                self.ok("start", "review", "--child", "reviewer-1")  # while verify runs
                shown = self.shown()
                self.assertEqual((shown["verify"].split()[1], shown["review"].split()[1]), ("running", "running"))
                for stage in ("fix", "qa"):
                    self.refused("start", stage)
                self.ok("done", first)
                self.refused("start", "fix")  # the other is still running
                self.ok("done", second)
                self.ok("start", "fix", "--child", "fixer-1")
                self.refused("start", "review")  # done: no second review
                self.refused("start", "verify")  # one round, and fix has started
        # The review may also start first, and verify then runs beside it.
        self.status_path.unlink()
        self.walk_to("verify")
        self.ok("start", "review")
        self.ok("start", "verify")
        self.refused("start", "fix")

    def test_fix_is_skipped_only_when_both_reviews_are(self):
        cases = {
            ("1", "none"): "pending",
            ("0", "bugs-and-regressions"): "pending",
            ("0", "none"): "skipped",
        }
        for (rounds, review), state in cases.items():
            with self.subTest(verify_rounds=rounds, review=review):
                self.write_run(
                    VALID_RUN.replace("verify_rounds: 2", f"verify_rounds: {rounds}").replace(
                        "review: bugs-and-regressions", f"review: {review}"
                    )
                )
                if self.status_path.exists():
                    self.status_path.unlink()
                self.assertEqual(self.shown()["fix"].split()[1], state)

    def test_unknown_stage_exits_2(self):
        for stage in ("deploy", "research"):
            with self.subTest(stage=stage):
                for command in ("start", "done", "retry"):
                    proc = self.status(command, stage)
                    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                    self.assertIn(stage, proc.stderr)

    def test_no_or_invalid_run_profile_exits_2(self):
        self.write_run(VALID_RUN.replace("track: medium", "track: huge"))
        self.assertEqual(self.status("show").returncode, 2)
        self.run_path.unlink()
        self.assertEqual(self.status("show").returncode, 2)


PAGE_FIELDS = ["repo", "feature", "stage", "child", "since", "waiting", "last_line", "updated"]
SHORT_RUN = VALID_RUN.split("chain:\n")[0] + "chain:\n  - build\n  - finalize\n"


class StatusPageTest(RepoCase):
    """Door 3: `<state>/cdv-harness/runs.json` and `runs.html`, one row per run of every repo."""

    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        self.page_env = dict(os.environ, XDG_STATE_HOME=str(self.state))
        self.page = self.state / "cdv-harness" / "runs.json"

    def make_repo(self, name, repo_name=None, run=VALID_RUN):
        repo = self.tmp / name
        (repo / ".claude" / "harness").mkdir(parents=True)
        if repo_name:
            (repo / ".claude" / "harness" / "profile.yaml").write_text(f"repo_name: {repo_name}\n")
        path = repo / ".specs" / "features" / "invoice-export" / "run.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(run)
        return repo

    def status(self, repo, *args):
        return script("run_status.py", "--root", repo, *args, env=self.page_env)

    def ok(self, repo, *args):
        proc = self.status(repo, *args)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc

    def rows(self):
        data = json.loads(self.page.read_text(encoding="utf-8"))
        self.assertEqual(list(data), ["runs"])
        return {row["repo"]: row for row in data["runs"]}

    def test_status_page_lists_every_run_of_every_repo(self):
        shop = self.make_repo("shop-checkout", repo_name="shop")
        blog = self.make_repo("blog-checkout", run=SHORT_RUN)  # no profile: the folder names the repo
        self.ok(shop, "start", "grilling", "--child", "orchestrator-1", "--waiting", "plan answers",
                "--line", "grilling: two questions open")
        self.ok(blog, "start", "build", "--child", "builder-9")
        rows = self.rows()
        self.assertEqual(sorted(rows), ["blog-checkout", "shop"])
        for row in rows.values():
            self.assertEqual(sorted(row), sorted(PAGE_FIELDS))
            self.assertEqual(row["feature"], "invoice-export")
            self.assertRegex(row["since"], TIME_RE)
            self.assertRegex(row["updated"], TIME_RE)
        shop_row = rows["shop"]
        self.assertEqual((shop_row["stage"], shop_row["child"]), ("grilling", "orchestrator-1"))
        self.assertEqual((shop_row["waiting"], shop_row["last_line"]), ("plan answers", "grilling: two questions open"))
        self.assertEqual((rows["blog-checkout"]["stage"], rows["blog-checkout"]["child"]), ("build", "builder-9"))
        self.assertEqual(rows["blog-checkout"]["waiting"], "")
        html_page = self.page.with_name("runs.html").read_text(encoding="utf-8")
        for text in ("shop", "blog-checkout", "invoice-export", "grilling: two questions open", "plan answers"):
            self.assertIn(text, html_page)

        # Each command that changes a stage rewrites the page; `show` and a refusal do not.
        self.ok(shop, "done", "grilling", "--line", "grilling done")
        self.assertEqual(self.rows()["shop"]["last_line"], "grilling done")
        self.assertEqual(self.rows()["shop"]["waiting"], "")  # the wait ended with the command
        before = self.page.read_bytes()
        self.ok(shop, "show")
        self.assertEqual(self.status(shop, "start", "build").returncode, 3)
        self.assertEqual(self.page.read_bytes(), before)

        # verify and review running together are both on the row.
        self.ok(shop, "start", "plan")
        self.ok(shop, "done", "plan")
        self.ok(shop, "start", "build")
        self.ok(shop, "done", "build")
        self.ok(shop, "start", "verify", "--child", "verifier-1")
        self.ok(shop, "start", "review", "--child", "reviewer-1")
        self.assertEqual(self.rows()["shop"]["stage"], "verify+review")
        self.assertEqual(self.rows()["shop"]["child"], "verifier-1+reviewer-1")

        # The run whose last stage is done keeps its row, with `stage: done`.
        self.ok(blog, "done", "build")
        self.ok(blog, "start", "finalize")
        self.ok(blog, "done", "finalize", "--line", "pull request open")
        rows = self.rows()
        self.assertEqual(sorted(rows), ["blog-checkout", "shop"])
        self.assertEqual((rows["blog-checkout"]["stage"], rows["blog-checkout"]["last_line"]), ("done", "pull request open"))
        self.assertIn("verify+review", self.page.with_name("runs.html").read_text(encoding="utf-8"))

    def test_a_merge_or_deploy_without_its_card_moment_shows_as_waiting_card(self):
        repo = self.make_repo("shop-checkout", repo_name="shop", run=SHORT_RUN)
        after_pr = repo / ".specs" / "features" / "invoice-export" / "after-pr.json"
        self.ok(repo, "start", "build")
        self.assertEqual(self.rows()["shop"]["waiting"], "")  # the after-PR path has not run
        # The deploy ended and the card moment is not written: `waiting: card`, also on the HTML page.
        after_pr.write_text(json.dumps({"pr": 5, "merged": True, "tag": "v1.5.0", "card": "APP-7", "owed": "deployed"}))
        self.ok(repo, "done", "build")
        self.assertEqual(self.rows()["shop"]["waiting"], "card")
        self.assertIn('<tr class="waiting">', self.page.with_name("runs.html").read_text(encoding="utf-8"))
        # The same after a merge; and what the orchestrator says the run waits for comes first.
        after_pr.write_text(json.dumps({"pr": 5, "merged": True, "card": "APP-7", "owed": "merged"}))
        self.ok(repo, "start", "finalize", "--waiting", "the screenshot gallery")
        self.assertEqual(self.rows()["shop"]["waiting"], "the screenshot gallery")
        # The moment written (nothing owed), or a file that is not the path's: waiting for nothing.
        for text in (json.dumps({"pr": 5, "merged": True, "card": "APP-7", "owed": "", "written": ["merged"]}),
                     json.dumps({"owed": "soon"}), "not json"):
            with self.subTest(after_pr=text):
                after_pr.with_name("status.json").unlink()  # the chain from its start again
                after_pr.write_text(json.dumps({"owed": "merged"}))
                self.ok(repo, "start", "build")
                self.assertEqual(self.rows()["shop"]["waiting"], "card")
                after_pr.write_text(text)
                self.ok(repo, "done", "build")
                self.assertEqual(self.rows()["shop"]["waiting"], "")

    def test_status_page_survives_two_writers_at_once(self):
        repos = [self.make_repo(f"repo-{n}", repo_name=f"app-{n}") for n in range(6)]
        # A busy machine: many rows already on the page make each writer's read-and-replace slow,
        # so the writers below overlap; every one of these rows must survive them too.
        old = [dict(dict.fromkeys(PAGE_FIELDS, "x"), repo=f"old-{n}", updated="2026-01-01T00:00:00Z") for n in range(20000)]
        self.page.parent.mkdir(parents=True)
        self.page.write_text(json.dumps({"runs": old}))
        for command in (("start", "grilling"), ("done", "grilling"), ("start", "plan")):
            procs = [
                subprocess.Popen(
                    [sys.executable, str(SCRIPTS / "run_status.py"), "--root", str(repo), *command],
                    env=self.page_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                for repo in repos
            ]
            for proc in procs:
                _out, err = proc.communicate(timeout=60)
                self.assertEqual(proc.returncode, 0, err)
            rows = self.rows()  # valid JSON
            with self.subTest(command=command):
                new = {repo: row for repo, row in rows.items() if repo.startswith("app-")}
                self.assertEqual(sorted(new), [f"app-{n}" for n in range(6)])
                self.assertEqual(len(rows), len(old) + 6)
                expected = "grilling" if command == ("start", "grilling") else ("plan" if command[0] == "start" else "next: plan")
                self.assertEqual({row["stage"] for row in new.values()}, {expected})
        leftovers = sorted(p.name for p in self.page.parent.iterdir() if not p.name.startswith("runs."))
        self.assertEqual(leftovers, [])

    def test_status_page_goes_under_xdg_state_home_or_the_home(self):
        repo = self.make_repo("one", repo_name="one")
        home = self.tmp / "home"
        env = {k: v for k, v in os.environ.items() if k != "XDG_STATE_HOME"}
        env["HOME"] = str(home)
        proc = script("run_status.py", "--root", repo, "start", "grilling", env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((home / ".local" / "state" / "cdv-harness" / "runs.json").is_file())
        self.assertFalse(self.page.exists())


class BriefTest(RepoCase):
    def setUp(self):
        super().setUp()
        self.write_repo_profile()
        references = self.repo / ".claude" / "harness" / "references"
        references.mkdir()
        for name in REFERENCES:
            (references / name).write_text("# Reference\n")

    def render(self, role="builder"):
        return script("brief.py", "--root", self.repo, "render", role)

    def test_brief_carries_profile_role_skill_references_gates_and_unattended_rule(self):
        self.write_run()
        proc = self.render("builder")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        brief = proc.stdout
        self.assertIn(".specs/features/invoice-export/run.yaml", brief)
        self.assertRegex(brief, r"Role: `builder`")
        self.assertRegex(brief, r"Skill to load: `tlc-spec-lean` \(`\.claude/skills/tlc-spec-lean/SKILL\.md`\)")
        for name in REFERENCES:
            with self.subTest(reference=name):
                self.assertIn(f".claude/harness/references/{name}", brief)
        for command in ("make test", "make format", "make analyse"):
            with self.subTest(gate=command):
                self.assertIn(f"`{command}`", brief)
        self.assertNotIn("cmd_test_frontend", brief)
        rule = re.search(r"Unattended rule.*", brief)
        self.assertIsNotNone(rule)
        self.assertIn("own-test-records", rule.group(0))
        self.assertRegex(rule.group(0), r"own test records")
        self.assertRegex(rule.group(0), r"Stop and ask before .*person or a live automation.*production.*deploys")

    def test_brief_names_the_worktree_the_child_works_in(self):
        # Criterion 14: the absolute path of the root the brief is rendered for, for every role.
        self.write_run()
        for role in ALL_ROLES:
            with self.subTest(role=role):
                brief = self.render(role).stdout
                line = [l for l in brief.splitlines() if l.startswith("Worktree: ")]
                self.assertEqual(len(line), 1, brief)
                self.assertTrue(line[0].startswith(f"Worktree: `{self.repo}` - "), line[0])
                self.assertRegex(line[0], r"started from it")
                self.assertRegex(line[0], r"no isolation of your own")
                self.assertRegex(line[0], r"never in another checkout")
        # Rendered for another root, it names that one.
        other = self.tmp / "run-worktree"
        (other / ".claude" / "harness").mkdir(parents=True)
        (other / ".claude" / "harness" / "profile.yaml").write_text(ROLE_PROFILE)
        run = other / ".specs" / "features" / "invoice-export" / "run.yaml"
        run.parent.mkdir(parents=True)
        run.write_text(VALID_RUN)
        brief = script("brief.py", "--root", other, "render", "builder").stdout
        self.assertIn(f"Worktree: `{other}` - ", brief)
        self.assertNotIn(str(self.repo), brief)

    def test_no_run_profile_exits_2(self):
        proc = self.render("builder")
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertEqual(proc.stdout, "")
        self.assertIn("no run profile", proc.stderr)

    def test_each_role_names_its_skill(self):
        self.write_run()
        skills = {
            "verifier": "tlc-spec-lean",
            "reviewer": "cdv-code-review",
            "fixer": "cdv-apply-review",
            "qa": "cdv-qa",
            "research": "cdv-research-round",
        }
        for role, skill in skills.items():
            with self.subTest(role=role):
                self.assertIn(f"Skill to load: `{skill}`", self.render(role).stdout)
        self.assertEqual(self.render("deployer").returncode, 2)

    def brief_sentences(self, brief, *patterns):
        regexes = [re.compile(p, re.I) for p in patterns]
        found = [s for s in sentences(brief) if all(r.search(s) for r in regexes)]
        self.assertTrue(found, f"no sentence of the brief holds all of {patterns}")
        return found

    def test_brief_tells_the_child_to_hand_off_at_its_piece_or_300k(self):
        run = self.write_run()
        handoffs = run.parent / "handoffs"
        handoffs.mkdir()
        (handoffs / "builder-01.md").write_text("# earlier\n")
        (handoffs / "builder-02.md").write_text("# earlier\n")
        for role in ALL_ROLES:
            with self.subTest(role=role):
                brief = self.render(role).stdout
                number = "03" if role == "builder" else "01"
                found = self.brief_sentences(
                    brief, r"piece is done", r"300k tokens", r"\bcommit\b",
                    rf"`\.specs/features/invoice-export/handoffs/{role}-{number}\.md`",
                )
                for part in (r"HEAD", r"tree is clean", r"test command.*result", r"what is next", r"what was not done"):
                    self.assertRegex(found[0], part)
                # The hook that says when the line is reached is named where the rule is.
                self.assertRegex(found[0], r"300k tokens \(the `context-line` hook says so after a tool call\)")
        orders = [s for s in sentences(ORDERS_TEMPLATE.read_text()) if "300k tokens" in s]
        self.assertEqual(len(orders), 1)
        self.assertRegex(" ".join(orders[0].split()),
                         r"300k tokens \(the `context-line` hook says so after a tool call\), whichever comes first")

    def test_kickoff_writes_standing_orders_and_every_brief_points_at_them(self):
        run = self.write_run()
        orders = run.parent / "standing-orders.md"
        proc = script("brief.py", "--root", self.repo, "orders")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        template = REPO_ROOT / "skills" / "cdv-kickoff" / "references" / "standing-orders.md"
        self.assertEqual(orders.read_text(), template.read_text())
        self.assertTrue((run.parent / "handoffs").is_dir())
        # A rule the developer added during the run survives a second `orders`.
        orders.write_text(template.read_text() + "\n10. Added by the developer.\n")
        self.assertEqual(script("brief.py", "orders", "--root", self.repo).returncode, 0)
        self.assertIn("Added by the developer", orders.read_text())
        for role in ALL_ROLES:
            with self.subTest(role=role):
                self.brief_sentences(self.render(role).stdout, r"`\.specs/features/invoice-export/standing-orders\.md`", r"read them first")
        # The kickoff runs it before any stage starts.
        step4 = step_text(4)
        assert_skill_sentence(self, step4, r"`brief\.py orders`", r"`standing-orders\.md`", r"`handoffs/`", r"before (any|the first) stage")
        # The template is host-neutral: it names no host tool and reaches the restart through the profile.
        text = template.read_text()
        self.assertNotRegex(text, r"mcp__")
        self.assertIn("`profile.restart_tool`", text)

    def test_brief_gates_run_only_the_touched_tests(self):
        self.write_run()
        brief = self.render("builder").stdout
        self.brief_sentences(
            brief, r"before a commit", r"only the tests of the files you touched", r"formatter and static analysis",
            r"changed files",
        )
        self.brief_sentences(brief, r"full suite", r"pull request's pipeline")
        self.assertNotRegex(brief, r"(?i)green before every commit")
        tests_line = [line for line in brief.splitlines() if "`cmd_test_backend`" in line]
        self.assertEqual(len(tests_line), 1)
        self.assertRegex(tests_line[0], r"tests of the files you touched")
        self.assertRegex(tests_line[0], r"limited to the touched test files")
        changed = [line for line in brief.splitlines() if line.startswith("- on the changed files")]
        self.assertEqual(len(changed), 1)
        for key in ("`cmd_format_backend`", "`cmd_static_analysis`"):
            self.assertIn(key, changed[0])

    def test_brief_keeps_the_fault_injection_line_only_when_on(self):
        for value, present in (("true", True), ("false", False)):
            self.write_run(VALID_RUN.replace("fault_injection: false", f"fault_injection: {value}"))
            for role in ("builder", "builder_risk"):
                with self.subTest(fault_injection=value, role=role):
                    brief = self.render(role).stdout
                    if present:
                        self.assertRegex(brief, r"break each guard once, see its test fail")
                    else:
                        self.assertNotRegex(brief, r"break each guard")

    def test_side_findings_go_to_findings_md_and_the_report_lists_them(self):
        self.write_run()
        for role in ALL_ROLES:
            with self.subTest(role=role):
                self.brief_sentences(
                    self.render(role).stdout, r"outside your task", r"`\.specs/features/invoice-export/findings\.md`",
                    r"no card",
                )
        report = section_text("The final report")
        assert_skill_sentence(self, report, r"`findings\.md`", r"each finding", r"task", r"helpdesk ticket", r"nothing")
        assert_skill_sentence(self, SKILL.read_text(encoding="utf-8"), r"outside (its|the) task", r"`findings\.md`", r"no card")

    def test_kickoff_restarts_through_restart_tool_and_never_asks_how_to_continue(self):
        assert_skill_sentence(
            self, SKILL.read_text(encoding="utf-8"), r"stage boundary", r"`handoffs/orchestrator-NN\.md`",
            r"`profile\.restart_tool`", r"ends? the turn",
        )
        assert_skill_sentence(
            self, SKILL.read_text(encoding="utf-8"), r"`profile\.restart_tool` is `none`", r"restart fails",
            r"go(es)? on with the next stage in this session", r"status line",
        )
        assert_skill_sentence(self, SKILL.read_text(encoding="utf-8"), r"never ends? a turn", r"ask .*how to continue")
        # The orchestrator's brief carries the machine's value of the key, `none` when unset.
        self.write_run()
        self.assertRegex(self.render("orchestrator").stdout, r"`profile\.restart_tool`: `none`")
        self.write_repo_profile(local=LOCAL_PROFILE + "restart_tool: host-restart-own-thread\n")
        orchestrator = self.render("orchestrator").stdout
        self.brief_sentences(orchestrator, r"stage boundary", r"`profile\.restart_tool`: `host-restart-own-thread`")
        self.brief_sentences(orchestrator, r"`none`", r"restart fails", r"go on with the next stage in this session", r"status line")
        # Nowhere is the developer asked to keep the run going.
        texts = {"cdv-kickoff/SKILL.md": SKILL.read_text(encoding="utf-8"), "standing-orders.md": ORDERS_TEMPLATE.read_text()}
        texts.update({f"brief {role}": self.render(role).stdout for role in ALL_ROLES})
        for name, text in texts.items():
            for pattern in ASK_TO_CONTINUE:
                with self.subTest(text=name, never=pattern):
                    self.assertNotRegex(text, rf"(?i){pattern}")

    def test_the_orchestrator_is_told_to_pass_the_card_to_the_after_pr_path(self):
        # `after_pr.py run` exits 2 with no `--card` where the ticket system is the card one, and
        # nothing in a run records its card: the brief and the standing orders tell the orchestrator.
        self.write_run()
        orchestrator = self.render("orchestrator").stdout
        found = self.brief_sentences(
            orchestrator, r"`--card <key or url>`", r"`after_pr\.py run`", r"first call", r"`--card none`",
            r"`profile\.ticket_system` is `none`", r"`notion`", r"exits `2`", r"before anything is merged",
        )
        self.assertRegex(found[0], r"it is `stop`")  # the run profile's own `after_pr`, `stop` when absent
        self.brief_sentences(orchestrator, r"exits `4`", r"moment the card owes", r"`cdv-notion-ticket`", r"run the script again")
        # The repository's ticket system and the run's answer are printed as they are.
        self.write_repo_profile(text=ROLE_PROFILE + "ticket_system: notion\n")
        self.write_run(VALID_RUN + 'after_pr: merge-when-green\nafter_pr_sentence: "merge it when green"\n')
        orchestrator = self.render("orchestrator").stdout
        self.brief_sentences(orchestrator, r"it is `merge-when-green`", r"`profile\.ticket_system` is `notion`")
        # Only the orchestrator runs the merge path: no other brief names the flag.
        for role in ALL_ROLES:
            if role != "orchestrator":
                with self.subTest(role=role):
                    self.assertNotIn("--card", self.render(role).stdout)
        orders = " ".join(ORDERS_TEMPLATE.read_text().split())
        rule = re.search(r"\*\*The merge path waits for the card\.\*\*(.*?)(?= ## |$)", orders)
        self.assertIsNotNone(rule)
        rule = rule.group(1)
        self.assertRegex(rule, r"orchestrator passes `--card <key or url>` to `after_pr\.py run` on its first call")
        self.assertRegex(rule, r"`--card none`")
        self.assertRegex(rule, r"`profile\.ticket_system` is `notion` the script exits `2` without it, before anything is merged")
        self.assertRegex(rule, r"exits `4`.{0,80}`cdv-notion-ticket`.{0,40}runs the script again")
        # The script still behaves as those texts say.
        after_pr = (REPO_ROOT / "skills" / "cdv-rollout" / "scripts" / "after_pr.py").read_text()
        self.assertIn('"--card"', after_pr)
        self.assertIn("pass `--card <key or url>`", after_pr)

    def test_run_flag_after_the_subcommand_is_accepted(self):
        # Two run profiles under the root: without `--run` both scripts refuse, so an output that
        # matches the `--run`-first one proves the flag after the subcommand was read.
        chosen = self.write_run()
        other = self.write_run(VALID_RUN.replace("feature: invoice-export", "feature: other-run"), slug="other-run")
        self.assertEqual(script("run_status.py", "--root", self.repo, "show").returncode, 2)
        self.assertEqual(script("brief.py", "--root", self.repo, "render", "builder").returncode, 2)

        start_first = script("run_status.py", "--root", self.repo, "--run", chosen, "start", "grilling")
        self.assertEqual(start_first.returncode, 0, start_first.stderr)
        before = script("run_status.py", "--root", self.repo, "--run", chosen, "show")
        after = script("run_status.py", "--root", self.repo, "show", "--run", chosen)
        root_after = script("run_status.py", "show", "--root", self.repo, "--run", chosen)
        for proc in (before, after, root_after):
            self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(after.stdout, before.stdout)
        self.assertEqual(root_after.stdout, before.stdout)
        self.assertIn("grilling running", after.stdout)
        done_after = script("run_status.py", "--root", self.repo, "done", "grilling", "--run", chosen, "--child", "c-1")
        self.assertEqual(done_after.returncode, 0, done_after.stderr)
        self.assertFalse((other.parent / "status.json").exists())

        brief_before = script("brief.py", "--root", self.repo, "--run", chosen, "render", "builder")
        brief_after = script("brief.py", "--root", self.repo, "render", "builder", "--run", chosen)
        self.assertEqual(brief_before.returncode, 0, brief_before.stderr)
        self.assertEqual(brief_after.returncode, 0, brief_after.stderr)
        self.assertEqual(brief_after.stdout, brief_before.stdout)
        self.assertIn(".specs/features/invoice-export/run.yaml", brief_after.stdout)


class OrchestratorProseTest(SkillProse):
    def test_next_stage_starts_without_a_prompt(self):
        self.assertSentence(r"`plan-then-build`", r"`autonomous`", r"stage ends", r"next stage", r"without a prompt")

    def test_capped_verifier_items_go_to_the_pr_tagged(self):
        self.assertSentence(r"`capped`", r"open item", r"`defect`", r"`proof-gap`", r"pull request description")
        self.assertSentence(r"`capped`", r"(continue|go on) to the QA")

    def test_stops_before_external_send_production_write_or_deploy(self):
        self.assertSentence(
            r"developer is away",
            r"stop and ask before",
            r"sends? (something )?to a person or a live automation",
            r"writes? in production",
            r"deploys?",
        )

    def test_one_way_door_switches_to_builder_risk(self):
        self.assertSentence(r"approved plan", r"one-way door", r"`builder_role: builder_risk`", r"before .*dispatch")

    def test_delegate_tool_none_runs_native_subagents_on_the_role_model(self):
        self.assertSentence(r"`profile\.delegate_tool`", r"`none`", r"native subagent", r"model of the role|role's model")

    def test_final_report_carries_the_four_result_block(self):
        report = section_text("The final report")
        assert_skill_sentence(self, report, r"fixed block", r"tlc review", r"code review", r"\bQA\b", r"pipeline")
        block = re.search(r"```text\n(.*?)```", report, re.S)
        self.assertIsNotNone(block, "the final report shows its fixed block")
        labels = [line.split(":")[0].strip() for line in block.group(1).splitlines() if line.strip()]
        self.assertEqual(labels, ["tlc review", "code review", "QA", "pipeline"])

    def test_a_finished_child_is_never_sent_a_second_message(self):
        self.assertSentence(r"finished child", r"never sent a second message", r"new child", r"handoff file")

    def test_kickoff_names_the_only_stops_of_a_run(self):
        self.assertSentence(
            r"run stops only at the stops of its run profile", r"decision that is the developer's", r"at its end"
        )
        self.assertSentence(r"\bhandoff\b", r"\brestart\b", r"\bworktree\b", r"failed child|child that failed", r"never a stop")

    def test_host_tool_keys_come_from_the_local_profile_and_the_core_names_none(self):
        self.assertSentence(*[rf"`profile\.{key}`" for key in HOST_TOOL_KEYS], r"local profile file", r"`none`")
        from helpers import SCHEMA, load_tool

        variables = load_tool().parse_schema_text(SCHEMA.read_text())["variables"]
        for key in HOST_TOOL_KEYS:
            with self.subTest(key=key):
                self.assertIn(key, variables)
                self.assertEqual((variables[key]["type"], variables[key]["required"]), ("string", False))
                self.assertRegex(variables[key]["description"], r"local profile file")
                self.assertRegex(variables[key]["description"], r"default `none`")
        # No concrete host tool (`mcp__<server>__<tool>`) in any core file outside the tests; the
        # generic matchers `mcp__.+` of the hook settings name no host.
        named = []
        for path in sorted(REPO_ROOT.rglob("*")):
            relative = path.relative_to(REPO_ROOT)
            if not path.is_file() or relative.parts[0] in (".git", "tests"):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            named += [f"{relative}: {m.group(0)}" for m in re.finditer(r"mcp__[A-Za-z0-9][A-Za-z0-9_-]*", text)]
        self.assertEqual(named, [])

    def test_kickoff_starts_every_run_in_a_fresh_worktree(self):
        step4 = step_text(4)
        assert_skill_sentence(
            self, step4, r"every run", r"fresh worktree", r"new branch", r"freshly fetched",
            r"`profile\.default_branch`", r"before any stage starts",
        )
        assert_skill_sentence(self, step4, r"through `profile\.worktree_setup_script` when (it is )?present")
        assert_skill_sentence(
            self, step4, r"`profile\.worktree_setup_script` (is )?`none`", r"`git fetch origin <profile\.default_branch>`",
            r"`git worktree add -b [^`]*origin/<profile\.default_branch>`",
        )
        assert_skill_sentence(self, step4, r"setup script (that )?fails", r"git commands", r"go on")
        assert_skill_sentence(self, step4, r"main checkout is never built in")
        # The run is placed by the script, after the run profile and the standing orders are written.
        self.assertLess(step4.index("`brief.py orders`"), step4.index("run_place.py move --run"))
        # A run of this repository stays in its thread; only a launch into another repository leaves
        # one behind, with the wording of D35.
        assert_skill_sentence(
            self, step_text(6), r"never leaves its thread", r"`profile\.worktree_tool` moves the thread itself",
            r"`profile\.worktree_tool` `none`", r"cut from this thread",
        )
        assert_skill_sentence(
            self, step_text(6), r"`profile\.launch_tool` starts the run in a thread of another repository", r"last message",
            r"\bfinished\b", r"names the thread that now runs the work", r"nothing will come back to it", r"relays nothing",
        )
        # The key is the consumer's, optional, `none` when absent.
        schema = (REPO_ROOT / "profile.schema.yaml").read_text(encoding="utf-8")
        block = re.search(r"^  worktree_setup_script:\n((?:    .*\n)+)", schema, re.M)
        self.assertIsNotNone(block, "profile.schema.yaml declares no worktree_setup_script")
        self.assertRegex(block.group(1), r"required: false")
        self.assertRegex(block.group(1), r"prints the worktree's path")
        self.assertRegex(block.group(1), r"`none`")
        # Every proposal is a worktree run.
        self.assertRegex(SKILL.read_text(encoding="utf-8"), r"`propose_profile\.py` always\s+proposes `workspace: worktree`")

    def test_thread_left_behind_says_it_is_finished_and_goes_quiet(self):
        kickoff = SKILL.read_text(encoding="utf-8")
        grilling = GRILLING.read_text(encoding="utf-8")
        moves = {
            "kickoff": (kickoff, r"`profile\.launch_tool` starts the run in a thread of another repository"),
            "grilling": (section_text("Closing", GRILLING), r"exit starts (the|a) kickoff in another thread"),
        }
        for name, (text, move) in moves.items():
            with self.subTest(skill=name):
                assert_skill_sentence(
                    self, text, move, r"last message", r"\bfinished\b", r"names the thread that now runs the work",
                    r"nothing will come back to it", r"relays nothing",
                )
        for text in (kickoff, grilling):
            self.assertNotRegex(text, r"(?i)relay (the|its) (questions?|status)")


# The house skills that describe the review pass of a run, and the sentences each must hold.
REVIEW_PASS_SKILLS = ["cdv-kickoff", "cdv-apply-review", "cdv-code-review"]
REVIEW_PASS_SENTENCES = [
    (r"after the build", r"one tlc review", r"one code review", r"same commit"),
    (r"one fixer", r"both lists"),
    (r"no second review",),
]
# What the text of one review pass never says: a Verifier that runs again, a review after the fixes.
SECOND_REVIEW = [
    r"`verify` starts again",
    r"verif\w* (round|runs?|starts?) again",
    r"review (runs|starts) again",
    r"(re-?run|repeat) the (verifier|review)",
]


class ReviewPassProseTest(unittest.TestCase):
    def test_skills_describe_one_review_pass_then_one_fixer(self):
        for name in REVIEW_PASS_SKILLS:
            text = (REPO_ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            parts = sentences(text)
            for patterns in REVIEW_PASS_SENTENCES:
                with self.subTest(skill=name, sentence=patterns):
                    regexes = [re.compile(p, re.I) for p in patterns]
                    self.assertTrue(
                        [s for s in parts if all(r.search(s) for r in regexes)],
                        f"no sentence of {name}/SKILL.md holds all of {patterns}",
                    )
            for pattern in SECOND_REVIEW:
                with self.subTest(skill=name, never=pattern):
                    self.assertEqual([s for s in parts if re.search(pattern, s, re.I)], [])

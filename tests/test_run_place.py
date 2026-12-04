"""A run lives in its worktree (plan S2, criteria 8 to 14): `run_place.py` says how the kickoff's
thread goes into the run's fresh worktree, launches a request of another repository there, and
moves first when the checkout's harness is older; the skill and the standing orders say the rest.

Every test reads the machine file from an XDG_CONFIG_HOME of its own, never the real one."""

import json
import re
import shlex
import unittest

from helpers import REPO_ROOT, HarnessTestCase, run
from test_kickoff_profile import BASE_SIGNALS, VALID_RUN, assert_skill_sentence, script, step_text

ORDERS_TEMPLATE = REPO_ROOT / "skills" / "cdv-kickoff" / "references" / "standing-orders.md"
FEATURE = "invoice-export"
BRANCH = f"feat/{FEATURE}"
REQUEST = "Export the invoices as CSV.\n\n- one row per invoice\n- \"quoted\" & <odd> characters stay\n"


class PlaceCase(HarnessTestCase):
    def setUp(self):
        super().setUp()
        self.config = self.tmp / "config"
        self.env["XDG_CONFIG_HOME"] = str(self.config)
        self.env["XDG_STATE_HOME"] = str(self.tmp / "state")
        self.repo = self.make_consumer("app")  # profile: repo_name app, default_branch main, prefixes feat, fix

    def machine(self, text):
        path = self.config / "cdv-harness" / "machine.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def local(self, text, repo=None):
        ((repo or self.repo) / ".claude" / "harness" / "profile.local.yaml").write_text(text)

    def place(self, *args, root=None):
        return script("run_place.py", "--root", root or self.repo, *args, env=self.env)

    def said(self, proc, code=0):
        """key -> the values of the `key: value` lines a call printed, in order."""
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        found = {}
        for line in proc.stdout.splitlines():
            key, _sep, value = line.partition(": ")
            found.setdefault(key, []).append(value)
        return found

    def write_run(self, root=None, text=VALID_RUN):
        path = (root or self.repo) / ".specs" / "features" / FEATURE / "run.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def linked(self, name="thread-1", at="origin/main"):
        """A linked worktree as a host makes one: its own branch name, cut from the default branch."""
        path = self.tmp / name
        self.git(self.repo, "worktree", "add", "-q", "-b", f"host/{name}", str(path), at)
        return path

    def commit_on_remote(self):
        """One more commit on the remote's default branch, which the main checkout does not hold."""
        (self.repo / "later.txt").write_text("later\n")
        self.git(self.repo, "add", "later.txt")
        self.git(self.repo, "commit", "-q", "-m", "chore: later")
        self.git(self.repo, "push", "-q", "origin", "main")
        self.git(self.repo, "reset", "-q", "--hard", "HEAD~1")
        self.git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")  # as last fetched: stale


class MoveTest(PlaceCase):
    def test_worktree_tool_set_names_the_call_the_branch_the_base_and_the_message(self):
        # Criterion 8.
        self.machine("worktree_tool: host-move-thread\n")
        run_path = self.write_run()
        said = self.said(self.place("move", "--run", run_path))
        self.assertRegex(said["place"][0], r"^host - .*`profile\.worktree_tool`: host-move-thread$")
        self.assertEqual(said["branch"], [BRANCH])
        self.assertRegex(said["base"][0], r"^origin/main \(the remote default branch\)$")
        message = said["message"][0]
        self.assertIn(f"adopt --run {run_path}", message)
        self.assertIn(f"`.specs/features/{FEATURE}/run.yaml`", message)
        self.assertIn(f"`.specs/features/{FEATURE}/standing-orders.md`", message)
        self.assertIn(f"`.specs/features/{FEATURE}/handoffs/orchestrator-01.md`", message)
        self.assertIn(str(run_path.parent / "handoffs" / "orchestrator-01.md"), said["write"][0])
        self.assertRegex(said["then"][0], r"^end the turn")
        self.assertRegex(said["then"][0], rf"move --run {re.escape(str(run_path))} --fallback")
        self.assertNotIn("run", said)  # nothing to cut from this session
        # The handoff file named is the next one.
        (run_path.parent / "handoffs").mkdir()
        (run_path.parent / "handoffs" / "orchestrator-01.md").write_text("# earlier\n")
        self.assertIn("handoffs/orchestrator-02.md`", self.said(self.place("move", "--run", run_path))["message"][0])

    def test_the_branch_prefix_is_one_of_the_profile(self):
        self.machine("worktree_tool: host-move-thread\n")
        run_path = self.write_run()
        self.assertEqual(self.said(self.place("move", "--run", run_path, "--prefix", "fix"))["branch"], [f"fix/{FEATURE}"])
        refused = self.place("move", "--run", run_path, "--prefix", "wip")
        self.assertEqual(refused.returncode, 2, refused.stdout)
        self.assertIn("branch_prefixes", refused.stderr)
        self.assertEqual(refused.stdout, "")

    def test_worktree_tool_none_cuts_the_worktree_and_the_session_goes_on_from_it(self):
        # Criterion 9: the two git commands, run as printed, then the run profile follows.
        run_path = self.write_run()
        (run_path.parent / "signals.json").write_text("{}\n")
        said = self.said(self.place("move", "--run", run_path))
        self.assertRegex(said["place"][0], r"^cut - `profile\.worktree_tool` is `none`")
        worktree = self.tmp / f"app-{FEATURE}"
        self.assertEqual(said["run"], [
            f"git -C {self.repo} fetch origin main",
            f"git -C {self.repo} worktree add -b {BRANCH} {worktree} origin/main",
        ])
        self.assertNotIn("message", said)
        self.assertRegex(said["then"][0], rf"adopt --run {re.escape(str(run_path))}`")
        self.assertIn("go on in this session from the worktree", said["then"][0])
        for command in said["run"]:
            run(shlex.split(command), env=self.env)
        self.assertEqual(self.git(worktree, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), BRANCH)
        adopted = self.said(self.place("adopt", "--run", run_path, root=worktree))
        self.assertRegex(adopted["place"][0], r"^adopted")
        self.assertTrue((worktree / ".specs" / "features" / FEATURE / "run.yaml").is_file())
        self.assertTrue((worktree / ".specs" / "features" / FEATURE / "signals.json").is_file())
        self.assertFalse(run_path.parent.exists())
        # A second adopt, after a restart, finds the run already there.
        self.assertRegex(self.said(self.place("adopt", "--run", run_path, root=worktree))["place"][0], r"already here")
        # And the run, asked again from its worktree, stays.
        again = self.said(self.place("move", "--run", worktree / ".specs" / "features" / FEATURE / "run.yaml", root=worktree))
        self.assertRegex(again["place"][0], r"^stay")
        self.assertNotIn("run", again)

    def test_worktree_setup_script_comes_first_with_the_git_commands_as_its_fallback(self):
        self.local("worktree_setup_script: scripts/new-worktree.sh\n")
        said = self.said(self.place("move", "--run", self.write_run()))
        self.assertRegex(said["place"][0], r"^cut")
        self.assertEqual(said["run"][0], f"scripts/new-worktree.sh {BRANCH}")
        self.assertRegex(said["from"][0], rf"^{re.escape(str(self.repo))} \(the main checkout\)")
        self.assertRegex(said["if it fails"][0], r"two git commands")
        self.assertEqual(len(said["run"]), 3)
        self.assertRegex(said["run"][2], r"worktree add -b")

    def test_fallback_cuts_even_where_the_host_tool_is_set(self):
        self.machine("worktree_tool: host-move-thread\n")
        said = self.said(self.place("move", "--run", self.write_run(), "--fallback"))
        self.assertRegex(said["place"][0], r"^cut - the fallback")
        self.assertNotIn("host-move-thread", "\n".join(sum(said.values(), [])))
        self.assertEqual(len(said["run"]), 2)

    def test_a_thread_already_in_a_fresh_worktree_stays(self):
        self.machine("worktree_tool: host-move-thread\n")
        worktree = self.linked()
        said = self.said(self.place("move", "--run", self.write_run(worktree), root=worktree))
        self.assertRegex(said["place"][0], rf"^stay - .*{re.escape(str(worktree))}$")
        self.assertEqual(said["run"], [f"git branch -m {BRANCH}"])
        self.assertNotIn("message", said)
        # Detached: the branch is created.
        self.git(worktree, "checkout", "-q", "--detach")
        self.assertEqual(self.said(self.place("move", "--run", self.write_run(worktree), root=worktree))["run"],
                         [f"git switch -c {BRANCH}"])

    def test_a_worktree_behind_the_default_branch_is_fast_forwarded_first(self):
        worktree = self.linked()
        self.commit_on_remote()
        said = self.said(self.place("move", "--run", self.write_run(worktree), root=worktree))
        self.assertRegex(said["place"][0], r"^stay")
        self.assertEqual(said["run"], ["git merge --ff-only origin/main", f"git branch -m {BRANCH}"])

    def test_a_worktree_with_work_of_its_own_is_not_the_run_s(self):
        self.machine("worktree_tool: host-move-thread\n")
        cases = {}
        ahead = self.linked("ahead")
        (ahead / "own.txt").write_text("own\n")
        self.git(ahead, "add", "own.txt")
        self.git(ahead, "commit", "-q", "-m", "feat: own work")
        cases["a commit of its own"] = ahead
        dirty = self.linked("dirty")
        (dirty / "CLAUDE.md").write_text("# changed\n")
        cases["a tracked change"] = dirty
        for name, worktree in cases.items():
            with self.subTest(worktree=name):
                said = self.said(self.place("move", "--run", self.write_run(worktree), root=worktree))
                self.assertRegex(said["place"][0], r"^host")
        # The main checkout, clean and current, is never the run's place either.
        self.assertRegex(self.said(self.place("move", "--run", self.write_run()))["place"][0], r"^host")

    def test_an_investigation_has_no_worktree(self):
        signals = dict(BASE_SIGNALS, intent="investigate")
        proposed = script("propose_profile.py", "--signals", json.dumps(signals))
        self.assertEqual(proposed.returncode, 0, proposed.stderr)
        self.machine("worktree_tool: host-move-thread\n")
        said = self.said(self.place("move", "--run", self.write_run(text=proposed.stdout)))
        self.assertRegex(said["place"][0], r"^here - an investigation")
        self.assertEqual(list(said), ["place"])

    def test_move_needs_a_valid_run_profile(self):
        for args in ([], ["--run", "missing.yaml"]):
            with self.subTest(args=args):
                proc = self.place("move", *args)
                self.assertEqual((proc.returncode, proc.stdout), (2, ""), proc.stderr)
        proc = self.place("move", "--run", self.write_run(text="schema: 1\n"))
        self.assertEqual((proc.returncode, proc.stdout), (2, ""), proc.stderr)
        self.assertIn("invalid run profile", proc.stderr)


class AdoptTest(PlaceCase):
    def test_a_run_with_no_plan_brings_its_profile_and_its_folder(self):
        source = self.repo / f"RUN-{FEATURE}.yaml"
        source.write_text(VALID_RUN)
        (self.repo / f"RUN-{FEATURE}").mkdir()
        (self.repo / f"RUN-{FEATURE}" / "standing-orders.md").write_text("# orders\n")
        worktree = self.linked()
        self.said(self.place("adopt", "--run", source, root=worktree))
        self.assertEqual((worktree / f"RUN-{FEATURE}.yaml").read_text(), VALID_RUN)
        self.assertTrue((worktree / f"RUN-{FEATURE}" / "standing-orders.md").is_file())
        self.assertFalse(source.exists())
        self.assertFalse((self.repo / f"RUN-{FEATURE}").exists())

    def test_two_run_profiles_are_refused_and_nothing_moves(self):
        source = self.write_run()
        worktree = self.linked()
        target = self.write_run(worktree, text=VALID_RUN + "# the worktree's\n")
        proc = self.place("adopt", "--run", source, root=worktree)
        self.assertEqual(proc.returncode, 3, proc.stdout)
        self.assertIn(str(source), proc.stderr)
        self.assertIn(str(target), proc.stderr)
        self.assertEqual(source.read_text(), VALID_RUN)
        self.assertIn("the worktree's", target.read_text())

    def test_bad_sources_exit_2(self):
        worktree = self.linked()
        # A relative path is refused even when it names a run profile from where the command runs.
        source = self.write_run()
        relative = script("run_place.py", "--root", worktree, "adopt", "--run", f".specs/features/{FEATURE}/run.yaml",
                          cwd=self.repo, env=self.env)
        self.assertEqual((relative.returncode, relative.stdout), (2, ""), relative.stderr)
        self.assertIn("absolute path", relative.stderr)
        self.assertTrue(source.is_file())
        source.unlink()
        cases = {
            "no file anywhere": self.repo / ".specs" / "features" / FEATURE / "run.yaml",
            "not a run profile": self.repo / "CLAUDE.md",
        }
        for name, source in cases.items():
            with self.subTest(source=name):
                proc = self.place("adopt", "--run", source, root=worktree)
                self.assertEqual((proc.returncode, proc.stdout), (2, ""), proc.stderr)


class LaunchTest(PlaceCase):
    def setUp(self):
        super().setUp()
        self.folder = self.repo / ".specs" / "features" / FEATURE
        self.folder.mkdir(parents=True)
        (self.folder / "request.md").write_text(REQUEST)

    def launch(self, repositories, *extra):
        signals = dict(BASE_SIGNALS, repositories=repositories)
        (self.folder / "signals.json").write_text(json.dumps(signals))
        return self.place("launch", "--signals", self.folder / "signals.json", "--request", self.folder / "request.md", *extra)

    def test_a_request_of_another_repository_is_launched_there_from_a_handoff_file(self):
        # Criterion 10.
        self.machine("launch_tool: host-launch-thread\n")
        said = self.said(self.launch(["billing"], "--answer", "Track: big", "--answer", "After the PR: stop"), code=3)
        handoff = self.folder / "handoffs" / "launch-01.md"
        self.assertEqual(said["handoff"], [str(handoff)])
        text = handoff.read_text()
        self.assertIn(REQUEST.rstrip("\n"), text)  # word for word
        self.assertIn("- Track: big\n- After the PR: stop\n", text)
        block = re.search(r"```json\n(.*?)\n```", text, re.S)
        self.assertEqual(json.loads(block.group(1)), dict(BASE_SIGNALS, repositories=["billing"]))
        self.assertRegex(said["place"][0], r"^other - the request belongs to `billing`, not to `app`$")
        self.assertEqual(said["call"], ["`profile.launch_tool`: host-launch-thread"])
        self.assertRegex(said["with"][0], r"project of the repository `billing`.*fresh worktree from its default branch")
        self.assertIn(str(handoff), said["message"][0])
        for part in (r"\bfinished\b", r"names the thread that now runs the work", r"nothing will come back to it",
                     r"relays nothing"):
            self.assertRegex(said["then"][0], part)
        self.assertNotIn("paste", said)
        # A second launch of the same folder writes the next file and keeps the first.
        self.assertEqual(self.said(self.launch(["billing"]), code=3)["handoff"], [str(handoff.with_name("launch-02.md"))])
        self.assertIn("- Track: big", handoff.read_text())
        self.assertIn("None.", handoff.with_name("launch-02.md").read_text())

    def test_launch_tool_none_prints_the_path_and_the_line_to_paste_and_stops(self):
        # Criterion 11.
        said = self.said(self.launch(["billing", "portal"]), code=3)
        handoff = self.folder / "handoffs" / "launch-01.md"
        self.assertTrue(handoff.is_file())
        self.assertEqual(said["handoff"], [str(handoff)])
        self.assertRegex(said["paste"][0], rf"^in a thread of `billing`: .*{re.escape(str(handoff))}")
        self.assertRegex(said["then"][0], r"`profile\.launch_tool` is `none`.*stop the run here")
        self.assertNotIn("call", said)
        self.assertIn("also changes `portal`", handoff.read_text())

    def test_a_request_of_this_repository_stays_and_writes_nothing(self):
        self.machine("launch_tool: host-launch-thread\n")
        for repositories in (["app"], ["billing", "app"], 1, 2):
            with self.subTest(repositories=repositories):
                said = self.said(self.launch(repositories))
                self.assertRegex(said["place"][0], r"^here - the request belongs to `app`$")
                self.assertEqual("note" in said, repositories == ["billing", "app"])
                self.assertFalse((self.folder / "handoffs").exists())

    def test_bad_input_exits_2_and_writes_nothing(self):
        cases = {"a name, not a list": "billing", "an empty list": [], "a list holding a number": ["billing", 3]}
        for name, repositories in cases.items():
            with self.subTest(repositories=name):
                proc = self.launch(repositories)
                self.assertEqual((proc.returncode, proc.stdout), (2, ""), proc.stderr)
                self.assertIn("`repositories`", proc.stderr)
        (self.folder / "request.md").write_text("\n")
        self.assertEqual(self.launch(["billing"]).returncode, 2)
        (self.folder / "request.md").unlink()
        self.assertEqual(self.launch(["billing"]).returncode, 2)
        self.assertFalse((self.folder / "handoffs").exists())


class CheckTest(PlaceCase):
    def lock(self, ref):
        (self.repo / ".claude" / "harness.lock").write_text(json.dumps({"schema": 1, "ref": ref}) + "\n")
        self.git(self.repo, "add", "-f", ".claude/harness.lock")
        self.git(self.repo, "commit", "-q", "-m", f"chore: harness {ref}")
        self.git(self.repo, "push", "-q", "origin", "main")

    def test_an_older_harness_moves_before_step_1(self):
        # Criterion 12: the remote moved to v0.6.0 after this checkout last fetched.
        self.lock("v0.5.0")
        self.lock("v0.6.0")
        self.git(self.repo, "reset", "-q", "--hard", "HEAD~1")
        self.git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        said = self.said(self.place("check"), code=3)
        self.assertRegex(said["place"][0], r"^older - this checkout runs cdv-harness v0\.5\.0, origin/main runs v0\.6\.0$")
        self.assertRegex(said["then"][0], r"before Step 1")
        self.assertRegex(said["run"][0], r"run_place\.py move --early --feature <slug> --request")

    def test_a_current_or_newer_harness_goes_on(self):
        self.lock("v0.6.0")
        self.assertRegex(self.said(self.place("check"))["place"][0], r"^current \(cdv-harness v0\.6\.0, v0\.6\.0 on origin/main\)")
        (self.repo / ".claude" / "harness.lock").write_text(json.dumps({"schema": 1, "ref": "v0.10.0"}) + "\n")
        self.assertRegex(self.said(self.place("check"))["place"][0], r"^current")  # 0.10 is newer than 0.6

    def test_nothing_to_compare_goes_on(self):
        self.assertRegex(self.said(self.place("check"))["place"][0], r"^current \(no harness ref")
        self.lock("a-branch-name")
        self.assertRegex(self.said(self.place("check"))["place"][0], r"^current \(no harness ref")
        self.assertRegex(self.said(self.place("check", root=self.tmp / "fakebin"))["place"][0], r"^current")

    def test_the_early_move_carries_the_request_and_no_run_profile(self):
        self.machine("worktree_tool: host-move-thread\n")
        said = self.said(self.place("move", "--early", "--feature", FEATURE, "--request", "the card of the CSV export"))
        self.assertRegex(said["place"][0], r"^host")
        self.assertEqual(said["branch"], [BRANCH])
        self.assertRegex(said["message"][0], r"`cdv-kickoff`\) from Step 0 on this request: the card of the CSV export ")
        self.assertNotIn("write", said)
        self.assertRegex(said["then"][0], r'move --early --feature invoice-export --request "the card of the CSV export" --fallback')
        self.machine("worktree_tool: none\n")
        cut = self.said(self.place("move", "--early", "--feature", FEATURE, "--request", "the card of the CSV export"))
        self.assertRegex(cut["place"][0], r"^cut")
        self.assertRegex(cut["then"][0], r"Step 0 of the kickoff skill read from there")
        self.assertNotRegex(cut["then"][0], r"adopt")
        for args in (["--feature", FEATURE], ["--request", "a card"], ["--feature", "Not A Slug", "--request", "a card"],
                     ["--feature", FEATURE, "--request", "two\nlines"]):
            with self.subTest(args=args):
                proc = self.place("move", "--early", *args)
                self.assertEqual((proc.returncode, proc.stdout), (2, ""), proc.stderr)


class PlaceTextTest(unittest.TestCase):
    """What only the skill text and the standing orders carry."""

    def test_step_0_checks_the_harness_before_the_request_is_read(self):
        step0 = step_text(0)
        assert_skill_sentence(self, step0, r"`python3 \.claude/skills/cdv-kickoff/scripts/run_place\.py check`")
        assert_skill_sentence(
            self, step0, r"Exit `3`", r"harness `ref` is older than its default branch's", r"before Step 1",
            r"`run_place\.py move --early", r"screen is asked from the current harness",
        )

    def test_step_1_launches_a_request_of_another_repository(self):
        step1 = step_text(1)
        assert_skill_sentence(self, step1, r"`request\.md`", r"run_place\.py launch --signals", r"`--answer <text>`")
        assert_skill_sentence(
            self, step1, r"Exit `3`", r"another repository than this thread's", r"`repositories` signal names it",
            r"no run is driven here with another repository's profile",
        )
        assert_skill_sentence(
            self, step1, r"`handoffs/launch-01\.md`", r"request word for word", r"answers given", r"signals",
            r"`profile\.launch_tool`", r"that repository's project", r"fresh worktree from its default branch", r"Step 6",
        )
        assert_skill_sentence(
            self, step1, r"`profile\.launch_tool` `none`", r"handoff file's path", r"one line to paste", r"stop the run there",
        )
        assert_skill_sentence(self, step1, r"`repositories`", r"list of their names", r"`profile\.repo_name`")

    def test_step_4_places_the_run_by_what_the_script_says(self):
        step4 = step_text(4)
        assert_skill_sentence(self, step4, r"run_place\.py move --run <run profile>`", r"`place:`")
        assert_skill_sentence(
            self, step4, r"`place: host`", r"`profile\.worktree_tool` is set", r"branch `<prefix>/<feature>`",
            r"from the remote default branch", r"continuation message", r"names the run profile, the standing orders and the handoff file",
            r"end the turn",
        )
        assert_skill_sentence(self, step4, r"call fails", r"`--fallback`")
        assert_skill_sentence(
            self, step4, r"`place: cut`", r"`profile\.worktree_tool` is `none`", r"`profile\.worktree_setup_script`",
            r"same session",
        )
        assert_skill_sentence(self, step4, r"`place: stay`", r"already works in a worktree")

    def test_children_start_from_the_run_s_worktree(self):
        assert_skill_sentence(
            self, step_text(6), r"`profile\.delegate_tool` child", r"from the run's worktree", r"`Worktree:` line",
            r"no isolation of its own", r"worktree's project", r"never in the main checkout",
        )
        orders = ORDERS_TEMPLATE.read_text(encoding="utf-8")
        assert_skill_sentence(self, orders, r"child is started from there", r"no isolation of\s+its own", r"main checkout")

    def test_a_step_of_a_few_tool_calls_is_the_orchestrator_s(self):
        # Criterion 13 (W2), in the standing orders every session reads and in the skill.
        for text in (ORDERS_TEMPLATE.read_text(encoding="utf-8"), step_text(6)):
            assert_skill_sentence(
                self, text, r"card write", r"Slack draft", r"\bmerge\b", r"pipeline read", r"orchestrator", r"never (by|through) a child",
            )
        self.assertRegex(ORDERS_TEMPLATE.read_text(encoding="utf-8"), r"(?m)^11\. \*\*A step of a few tool calls is the orchestrator's\.\*\*")

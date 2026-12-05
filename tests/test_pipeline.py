"""The pull request is watched and delivered: watch_pipeline.py against fake PR clients, and the
delivery prose of cdv-finalize, cdv-notion-ticket, cdv-rollout and cdv-kickoff (S5)."""

import json
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path

from helpers import REPO_ROOT, HarnessTestCase
from test_kickoff_profile import sentences

WATCH = REPO_ROOT / "skills" / "cdv-finalize" / "scripts" / "watch_pipeline.py"

# A fake `gh`: `run list` and `run view` answer from the JSON state file named by $FAKE_PR_STATE.
FAKE_GH = """#!{python}
import json, os, sys
state = json.load(open(os.environ["FAKE_PR_STATE"]))
args = sys.argv[1:]
with open(os.environ["FAKE_PR_STATE"] + ".calls", "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["run", "list"]:
    print(json.dumps(state["runs"]))
elif args[:2] == ["run", "view"]:
    print(json.dumps({{"jobs": state["jobs"].get(args[2], [])}}))
else:
    sys.exit("fake gh: unexpected " + " ".join(args))
"""

# A fake Bitbucket-style client: `pipelines --branch B` lines, `pipelines --steps N` tab-separated.
FAKE_BB = """#!{python}
import json, os, sys
args = sys.argv[1:]
if args == ["--help"]:
    print("usage: bb {{pr,pipelines,auth}} ...")
    sys.exit(0)
state = json.load(open(os.environ["FAKE_PR_STATE"]))
with open(os.environ["FAKE_PR_STATE"] + ".calls", "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:1] == ["pipelines"] and "--steps" in args:
    for step in state["steps"]:
        print("\\t".join(step))
elif args[:1] == ["pipelines"]:
    for line in state["runs"]:
        print(line)
else:
    sys.exit("fake bb: unexpected " + " ".join(args))
"""

# A PR client with no pipelines command.
FAKE_PLAIN = """#!{python}
import sys
if sys.argv[1:] == ["--help"]:
    print("usage: prcli {{pr,auth}} ...\\n  pr create   open a pull request\\n  auth login  store a token")
    sys.exit(0)
sys.exit(2)
"""


class WatchPipelineTest(HarnessTestCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "repo"
        (self.root / ".claude" / "harness").mkdir(parents=True)
        self.state = self.tmp / "pr-state.json"

    def client(self, name, body, state=None):
        path = self.bin_dir / name
        path.write_text(body.format(python=sys.executable))
        path.chmod(0o755)
        (self.root / ".claude" / "harness" / "profile.yaml").write_text(f"pr_cli: {path}\n")
        if state is not None:
            self.state.write_text(json.dumps(state))
        return path

    def watch(self, *args, timeout="20", ref=("--branch", "feat/invoice-export")):
        env = dict(self.env, FAKE_PR_STATE=str(self.state))
        return subprocess.run(
            [sys.executable, str(WATCH), "--root", str(self.root), *ref,
             "--timeout", timeout, "--interval", "0.2", *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )

    def calls(self):
        log = Path(str(self.state) + ".calls")
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def pushed_and_local(self, push=True):
        """The root as a checkout whose HEAD is one commit past what the remote holds of the branch:
        (the remote's head, the local HEAD). With `push=False` the remote does not hold the branch."""
        remote = self.tmp / "remote.git"
        self.git(self.tmp, "init", "-q", "--bare", str(remote))
        self.git(self.root, "init", "-q", "-b", "feat/invoice-export")
        self.git(self.root, "remote", "add", "origin", str(remote))
        self.git(self.root, "commit", "-q", "--allow-empty", "-m", "feat: pushed")
        pushed = self.git(self.root, "rev-parse", "HEAD").stdout.strip()
        if push:
            self.git(self.root, "push", "-q", "origin", "feat/invoice-export")
        self.git(self.root, "commit", "-q", "--allow-empty", "-m", "feat: not pushed")
        return pushed, self.git(self.root, "rev-parse", "HEAD").stdout.strip()

    def gh_run(self, status, conclusion="", sha="a1b2c3d4e5f6"):
        return {"databaseId": 7, "headSha": sha, "status": status, "conclusion": conclusion, "workflowName": "ci"}

    def test_successful_run_exits_0(self):
        self.client("gh", FAKE_GH, {"runs": [self.gh_run("completed", "success")], "jobs": {}})
        proc = self.watch()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("green", proc.stdout.splitlines()[-1])

    def test_failed_run_exits_1_naming_the_failed_step(self):
        jobs = {
            "7": [
                {"name": "tests", "conclusion": "failure", "steps": [
                    {"name": "Set up job", "conclusion": "success"},
                    {"name": "Run unit tests", "conclusion": "failure"},
                    {"name": "Upload report", "conclusion": "skipped"},
                ]}
            ]
        }
        self.client("gh", FAKE_GH, {"runs": [self.gh_run("completed", "failure")], "jobs": jobs})
        proc = self.watch()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        last = proc.stdout.splitlines()[-1]
        self.assertIn("red", last)
        self.assertIn("Run unit tests", last)
        self.assertNotIn("Set up job", last)

    def test_no_terminal_state_before_the_timeout_exits_3(self):
        self.client("gh", FAKE_GH, {"runs": [self.gh_run("in_progress")], "jobs": {}})
        started = time.monotonic()
        proc = self.watch(timeout="1")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertLess(time.monotonic() - started, 10)

    def test_client_without_pipelines_exits_2(self):
        self.client("prcli", FAKE_PLAIN)
        proc = self.watch()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("pipelines", proc.stderr)
        for value in (str(self.tmp / "no-such-dir" / "gh"), "gh-missing-client", "gh"):
            with self.subTest(missing_client=value):
                (self.root / ".claude" / "harness" / "profile.yaml").write_text(f"pr_cli: {value}\n")
                env = dict(self.env, FAKE_PR_STATE=str(self.state), PATH=str(self.tmp / "empty-path"))
                proc = subprocess.run(
                    [sys.executable, str(WATCH), "--root", str(self.root), "--branch", "feat/invoice-export",
                     "--timeout", "2", "--interval", "0.2"],
                    capture_output=True, text=True, env=env, timeout=60,
                )
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertIn(Path(value).name, proc.stderr)

    def test_missing_or_none_pr_cli_exits_2(self):
        for text in ("", "pr_cli: none\n"):
            with self.subTest(profile=text):
                (self.root / ".claude" / "harness" / "profile.yaml").write_text(text)
                self.assertEqual(self.watch().returncode, 2)

    def test_runs_of_another_commit_are_not_read(self):
        self.client("gh", FAKE_GH, {"runs": [self.gh_run("completed", "failure", sha="0ldc0mm17")], "jobs": {}})
        proc = self.watch("--commit", "a1b2c3d4e5f6", timeout="1")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)

    def test_one_red_workflow_of_the_commit_makes_it_red(self):
        runs = [self.gh_run("completed", "success"), dict(self.gh_run("completed", "failure"), databaseId=8, workflowName="lint")]
        jobs = {"8": [{"name": "lint", "conclusion": "failure", "steps": [{"name": "Static analysis", "conclusion": "failure"}]}]}
        self.client("gh", FAKE_GH, {"runs": runs, "jobs": jobs})
        proc = self.watch()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Static analysis", proc.stdout.splitlines()[-1])

    def test_bitbucket_style_client_green_and_red(self):
        self.client("bb", FAKE_BB, {"runs": ["#41 COMPLETED SUCCESSFUL feat/invoice-export a1b2c3d4e"], "steps": []})
        self.assertEqual(self.watch().returncode, 0)
        self.state.write_text(json.dumps({
            "runs": ["#42 COMPLETED FAILED feat/invoice-export a1b2c3d4e"],
            "steps": [["COMPLETED", "SUCCESSFUL", "Build"], ["COMPLETED", "FAILED", "Run unit tests"]],
        }))
        proc = self.watch()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("Run unit tests", proc.stdout.splitlines()[-1])
        self.state.write_text(json.dumps({"runs": ["#43 IN_PROGRESS  feat/invoice-export a1b2c3d4e"], "steps": []}))
        self.assertEqual(self.watch(timeout="1").returncode, 3)

    # -- 35: the head of the branch on the remote, never the folder's HEAD ------------------------

    def test_with_no_commit_the_remote_head_is_watched_not_the_local_head(self):
        pushed, local = self.pushed_and_local()
        self.assertNotEqual(pushed, local)
        runs = [dict(self.gh_run("completed", "failure", sha=local), databaseId=9),
                self.gh_run("completed", "success", sha=pushed)]
        self.client("gh", FAKE_GH, {"runs": runs, "jobs": {}})
        proc = self.watch()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(pushed[:9], proc.stdout.splitlines()[-1])
        # Only the local HEAD has a run: the remote's head has none yet, so nothing is green or red.
        self.state.write_text(json.dumps({"runs": runs[:1], "jobs": {}}))
        proc = self.watch(timeout="1")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn(pushed[:9], proc.stdout)

    def test_remote_head_is_asked_of_the_remote_not_read_from_the_tracking_ref(self):
        pushed, _ = self.pushed_and_local()
        other = self.tmp / "other"
        self.git(self.tmp, "clone", "-q", "-b", "feat/invoice-export", str(self.tmp / "remote.git"), str(other))
        self.git(other, "commit", "-q", "--allow-empty", "-m", "fix: pushed from elsewhere")
        self.git(other, "push", "-q", "origin", "feat/invoice-export")
        newest = self.git(other, "rev-parse", "HEAD").stdout.strip()
        runs = [self.gh_run("completed", "success", sha=newest), dict(self.gh_run("completed", "failure", sha=pushed), databaseId=9)]
        self.client("gh", FAKE_GH, {"runs": runs, "jobs": {}})
        proc = self.watch()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(newest[:9], proc.stdout.splitlines()[-1])

    def test_commit_given_wins_over_the_remote_head(self):
        pushed, local = self.pushed_and_local()
        runs = [dict(self.gh_run("completed", "failure", sha=local), databaseId=9),
                self.gh_run("completed", "success", sha=pushed)]
        self.client("gh", FAKE_GH, {"runs": runs, "jobs": {}})
        proc = self.watch("--commit", local)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn(local[:9], proc.stdout.splitlines()[-1])

    def test_branch_the_remote_does_not_hold_falls_to_the_newest_run_not_the_local_head(self):
        _, local = self.pushed_and_local(push=False)
        self.client("gh", FAKE_GH, {"runs": [self.gh_run("completed", "success", sha="0ther5ha0000")], "jobs": {}})
        proc = self.watch()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn(local[:9], proc.stdout)

    def test_remote_named_by_the_flag_is_the_one_asked(self):
        pushed, local = self.pushed_and_local()
        self.git(self.root, "remote", "rename", "origin", "upstream")
        runs = [dict(self.gh_run("completed", "failure", sha=local), databaseId=9),
                self.gh_run("completed", "success", sha=pushed)]
        self.client("gh", FAKE_GH, {"runs": runs[:1], "jobs": {}})
        proc = self.watch("--remote", "upstream", timeout="1")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn(pushed[:9], proc.stdout)

    # -- 36: the pipeline whose ref is the tag ----------------------------------------------------

    def test_tag_finds_the_pipeline_whose_ref_is_the_tag(self):
        runs = ["#52 COMPLETED FAILED main a1b2c3d4e", "#51 COMPLETED SUCCESSFUL v1.4.0 a1b2c3d4e",
                "#50 COMPLETED FAILED v1.3.9 0f0f0f0f0"]
        self.client("bb", FAKE_BB, {"runs": runs, "steps": []})
        proc = self.watch(ref=("--tag", "v1.4.0"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("#51", proc.stdout.splitlines()[-1])
        self.assertIn(["pipelines", "--tag", "v1.4.0"], self.calls())
        self.assertFalse([c for c in self.calls() if "--branch" in c])

    def test_tag_whose_pipeline_failed_exits_1_naming_the_step(self):
        self.client("bb", FAKE_BB, {
            "runs": ["#53 COMPLETED SUCCESSFUL main a1b2c3d4e", "#52 COMPLETED FAILED v1.4.0 a1b2c3d4e"],
            "steps": [["COMPLETED", "SUCCESSFUL", "Build"], ["COMPLETED", "FAILED", "Deploy"]],
        })
        proc = self.watch(ref=("--tag", "v1.4.0"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("Deploy", proc.stdout.splitlines()[-1])

    def test_tag_with_no_run_within_the_timeout_exits_3(self):
        self.client("bb", FAKE_BB, {"runs": ["#52 COMPLETED SUCCESSFUL main a1b2c3d4e",
                                             "#50 COMPLETED SUCCESSFUL v1.3.9 0f0f0f0f0"], "steps": []})
        started = time.monotonic()
        proc = self.watch(ref=("--tag", "v1.4.0"), timeout="1")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("v1.4.0", proc.stdout)
        self.assertLess(time.monotonic() - started, 10)
        self.state.write_text(json.dumps({"runs": [], "steps": []}))
        self.assertEqual(self.watch(ref=("--tag", "v1.4.0"), timeout="1").returncode, 3)

    def test_tag_does_not_take_the_local_or_remote_head_as_its_commit(self):
        pushed, _ = self.pushed_and_local()
        self.client("bb", FAKE_BB, {"runs": ["#51 COMPLETED SUCCESSFUL v1.4.0 a1b2c3d4e"], "steps": []})
        proc = self.watch(ref=("--tag", "v1.4.0"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn(pushed[:9], proc.stdout)
        proc = self.watch("--commit", "0f0f0f0f0", ref=("--tag", "v1.4.0"), timeout="1")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)

    def test_tag_on_gh_reads_the_runs_of_that_ref(self):
        self.client("gh", FAKE_GH, {"runs": [self.gh_run("completed", "success")], "jobs": {}})
        proc = self.watch(ref=("--tag", "v1.4.0"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        listed = [c for c in self.calls() if c[:2] == ["run", "list"]]
        self.assertTrue(listed)
        self.assertEqual(listed[0][listed[0].index("--branch") + 1], "v1.4.0")

    def test_branch_or_tag_is_required_and_never_both(self):
        self.client("bb", FAKE_BB, {"runs": [], "steps": []})
        for ref in ((), ("--branch", "main", "--tag", "v1.4.0")):
            with self.subTest(ref=ref):
                proc = self.watch(ref=ref, timeout="1")
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertEqual(self.calls(), [])

    # -- 37: a step that did not run is not a failure ---------------------------------------------

    def test_successful_run_with_a_step_that_did_not_run_exits_0(self):
        for result in ("SKIPPED", "NOT_RUN"):
            with self.subTest(step=result):
                self.client("bb", FAKE_BB, {
                    "runs": ["#44 COMPLETED SUCCESSFUL feat/invoice-export a1b2c3d4e"],
                    "steps": [["COMPLETED", "SUCCESSFUL", "Build"], ["COMPLETED", result, "Deploy preview"]],
                })
                proc = self.watch()
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("green", proc.stdout.splitlines()[-1])
                self.assertNotIn("Deploy preview", proc.stdout)

    def test_failed_run_names_the_failed_step_not_the_ones_that_did_not_run(self):
        self.client("bb", FAKE_BB, {
            "runs": ["#45 COMPLETED FAILED feat/invoice-export a1b2c3d4e"],
            "steps": [["COMPLETED", "SUCCESSFUL", "Build"], ["COMPLETED", "SKIPPED", "Deploy preview"],
                      ["COMPLETED", "NOT_RUN", "Warm the cache"], ["COMPLETED", "FAILED", "Run unit tests"],
                      ["COMPLETED", "NOT_RUN", "Publish"]],
        })
        proc = self.watch()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        last = proc.stdout.splitlines()[-1]
        self.assertIn("red: Run unit tests", last)
        for name in ("Deploy preview", "Warm the cache", "Publish", "Build"):
            self.assertNotIn(name, last)

    def test_failed_run_names_a_step_that_ended_in_error(self):
        self.client("bb", FAKE_BB, {
            "runs": ["#46 COMPLETED ERROR feat/invoice-export a1b2c3d4e"],
            "steps": [["COMPLETED", "STOPPED", "Lint"], ["COMPLETED", "ERROR", "Build image"]],
        })
        proc = self.watch()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        last = proc.stdout.splitlines()[-1]
        self.assertIn("red: Build image", last)
        self.assertNotIn("Lint", last)

    def test_failed_run_with_no_failed_step_names_none(self):
        self.client("bb", FAKE_BB, {
            "runs": ["#47 COMPLETED STOPPED feat/invoice-export a1b2c3d4e"],
            "steps": [["COMPLETED", "SUCCESSFUL", "Build"], ["COMPLETED", "NOT_RUN", "Publish"]],
        })
        proc = self.watch()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        last = proc.stdout.splitlines()[-1]
        self.assertIn("step unknown", last)
        self.assertNotIn("Publish", last)

    def test_gh_run_that_was_skipped_is_not_red(self):
        runs = [self.gh_run("completed", "success"), dict(self.gh_run("completed", "skipped"), databaseId=8, workflowName="deploy")]
        self.client("gh", FAKE_GH, {"runs": runs, "jobs": {}})
        self.assertEqual(self.watch().returncode, 0)


class BitbucketClientTest(unittest.TestCase):
    """The bundled client's `pipelines --steps`, with its API call replaced (no network)."""

    def test_pipelines_steps_prints_state_result_and_name(self):
        import contextlib
        import importlib.machinery
        import importlib.util
        import io

        path = REPO_ROOT / "skills" / "cdv-open-pr" / "scripts" / "bb"
        loader = importlib.machinery.SourceFileLoader("bb_client", str(path))
        spec = importlib.util.spec_from_loader("bb_client", loader)
        bb = importlib.util.module_from_spec(spec)
        writes = sys.dont_write_bytecode
        sys.dont_write_bytecode = True  # no __pycache__ beside the vendored client
        try:
            loader.exec_module(bb)
        finally:
            sys.dont_write_bytecode = writes
        asked = []

        def fake_call(method, api_path, body=None, header=None):
            asked.append(api_path)
            if api_path.startswith("/pipelines/?"):
                return {"values": [{"build_number": 42, "uuid": "{abc-1}"}, {"build_number": 41, "uuid": "{abc-0}"}]}
            return {"values": [
                {"name": "Build", "state": {"name": "COMPLETED", "result": {"name": "SUCCESSFUL"}}},
                {"name": "Run unit tests", "state": {"name": "COMPLETED", "result": {"name": "FAILED"}}},
            ]}

        bb.call = fake_call
        out = io.StringIO()
        argv = sys.argv
        sys.argv = ["bb", "pipelines", "--steps", "42"]
        try:
            with contextlib.redirect_stdout(out):
                bb.main()
        finally:
            sys.argv = argv
        self.assertEqual(out.getvalue().splitlines(), ["COMPLETED\tSUCCESSFUL\tBuild", "COMPLETED\tFAILED\tRun unit tests"])
        self.assertEqual(asked[-1], "/pipelines/%7Babc-1%7D/steps/")

    def test_pipelines_tag_prints_only_the_runs_whose_ref_is_the_tag(self):
        import contextlib
        import importlib.machinery
        import importlib.util
        import io

        path = REPO_ROOT / "skills" / "cdv-open-pr" / "scripts" / "bb"
        loader = importlib.machinery.SourceFileLoader("bb_client_tag", str(path))
        spec = importlib.util.spec_from_loader("bb_client_tag", loader)
        bb = importlib.util.module_from_spec(spec)
        writes = sys.dont_write_bytecode
        sys.dont_write_bytecode = True  # no __pycache__ beside the vendored client
        try:
            loader.exec_module(bb)
        finally:
            sys.dont_write_bytecode = writes

        def run_of(number, result, ref_type, ref_name):
            return {"build_number": number, "state": {"name": "COMPLETED", "result": {"name": result}},
                    "target": {"ref_type": ref_type, "ref_name": ref_name, "commit": {"hash": "a1b2c3d4e5f6a7b8"}}}

        asked = []

        def fake_call(method, api_path, body=None, header=None):
            asked.append(api_path)
            return {"values": [
                run_of(55, "SUCCESSFUL", "branch", "main"),
                run_of(54, "FAILED", "annotated_tag", "v1.4.0"),
                run_of(53, "SUCCESSFUL", "branch", "v1.4.0"),  # a branch that shares the tag's name
                run_of(52, "SUCCESSFUL", "tag", "v1.4.0"),
                run_of(51, "SUCCESSFUL", "tag", "v1.3.9"),
            ]}

        bb.call = fake_call
        out = io.StringIO()
        argv = sys.argv
        sys.argv = ["bb", "pipelines", "--tag", "v1.4.0"]
        try:
            with contextlib.redirect_stdout(out):
                bb.main()
        finally:
            sys.argv = argv
        self.assertEqual(out.getvalue().splitlines(),
                         ["#54 COMPLETED FAILED v1.4.0 a1b2c3d4e", "#52 COMPLETED SUCCESSFUL v1.4.0 a1b2c3d4e"])
        self.assertEqual(len(asked), 1)
        self.assertNotIn("target.branch", asked[0])


def skill_sentences(name):
    return sentences((REPO_ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8"))


class DeliveryProseTest(unittest.TestCase):
    def assertSentence(self, skill, *patterns):
        regexes = [re.compile(p, re.I) for p in patterns]
        found = [s for s in skill_sentences(skill) if all(r.search(s) for r in regexes)]
        self.assertTrue(found, f"no sentence of {skill}/SKILL.md holds all of {patterns}")
        return found

    def test_red_pipeline_is_fixed_in_the_same_pr_twice_at_most(self):
        self.assertSentence(
            "cdv-finalize",
            r"pipeline is red",
            r"fix the failure",
            r"same pull request",
            r"watch (it )?again",
            r"at most twice",
            r"report the status (it|the pipeline) ended on",
        )

    def test_rollout_calls_the_closing_moment_and_comments_each_step(self):
        self.assertSentence(
            "cdv-rollout", r"\bmerged or deployed\b", r"closing moment of `cdv-notion-ticket`",
            r"`O que muda:` rewritten as 1 to 3 items of what changed", r"status of that event",
        )
        self.assertNotIn("Fechamento", (REPO_ROOT / "skills" / "cdv-rollout" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertSentence(
            "cdv-rollout", r"each manual production step", r"one comment on the card", r"what ran, when, by whom, the result",
            r"no line in the body",
        )
        self.assertSentence("cdv-rollout", r"production steps", r"not automatic", r"one per question")
        text = (REPO_ROOT / "skills" / "cdv-rollout" / "SKILL.md").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"ticket_status_|write one line on the card")

    def test_approved_plan_goes_to_a_child_page_of_the_task_card_not_a_commit(self):
        self.assertSentence(
            "cdv-kickoff",
            r"every track that has a plan",
            r"approved plan",
            r"child page of the task card",
            r"never added to a commit",
        )
        text = (REPO_ROOT / "skills" / "cdv-kickoff" / "SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn("page under the project", text)


if __name__ == "__main__":
    unittest.main()

"""Pull requests, merge and deploy (S5): the reviewers key of `cdv-open-pr`, `bb pr merge` against a
stubbed Bitbucket API, the after-PR answer run by `after_pr.py` (wait for the pipeline, merge, tag,
then the production steps of `cdv-rollout`), the next version tag, and the cleanup `cdv-rollout`
offers for the run's own worktree."""

import datetime
import json
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import card_fixtures as cf
from helpers import REPO_ROOT, HarnessTestCase
from test_kickoff_profile import VALID_RUN, sentences

BB = REPO_ROOT / "skills" / "cdv-open-pr" / "scripts" / "bb"
AFTER_PR = REPO_ROOT / "skills" / "cdv-rollout" / "scripts" / "after_pr.py"
OPEN_PR = REPO_ROOT / "skills" / "cdv-open-pr"
ROLLOUT_SKILL = REPO_ROOT / "skills" / "cdv-rollout" / "SKILL.md"
KICKOFF_SKILL = REPO_ROOT / "skills" / "cdv-kickoff" / "SKILL.md"

MERGE_HASH = "4f1c2e9a7b3d5c6e8f0a1b2c3d4e5f6a7b8c9d0e"
ME = "{00000000-0000-0000-0000-00000000000a}"
REVIEWER = "{00000000-0000-0000-0000-00000000000b}"


def assert_sentence(case, path, *patterns):
    """Some one sentence of the file at `path` holds every pattern."""
    regexes = [re.compile(p, re.I) for p in patterns]
    found = [s for s in sentences(path.read_text(encoding="utf-8")) if all(r.search(s) for r in regexes)]
    case.assertTrue(found, f"no sentence of {path.relative_to(REPO_ROOT)} holds all of {patterns}")
    return found


# -- a stubbed Bitbucket API ------------------------------------------------------------------


def pull_request(number, state="OPEN"):
    return {
        "id": number,
        "state": state,
        "title": "feat(export): invoices as CSV",
        "draft": False,
        "source": {"branch": {"name": "feat/invoice-export"}},
        "destination": {"branch": {"name": "main"}},
        "author": {"display_name": "Test Author"},
        "links": {"html": {"href": f"https://example.com/acme/app/pull-requests/{number}"}},
    }


class StubApi:
    """`/2.0/...` of the Bitbucket API on a local port: PR 5 merges, PR 6 has conflicts, PR 7 is
    declined. Every request is recorded as (method, path, JSON body)."""

    def __init__(self):
        self.requests = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, code, payload):
                raw = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def handle_any(self, method):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"null") if length else None
                path = self.path
                api.requests.append((method, path, body))
                repo = "/2.0/repositories/acme/app"
                if path == "/2.0/user":
                    return self.answer(200, {"uuid": ME, "display_name": "Test Author"})
                if path.startswith(repo + "/effective-default-reviewers"):
                    return self.answer(200, {"values": [{"user": {"uuid": REVIEWER}}, {"user": {"uuid": ME}}]})
                if method == "GET" and path.startswith(repo + "/pullrequests?"):
                    return self.answer(200, {"values": []})
                if method == "POST" and path == repo + "/pullrequests":
                    return self.answer(201, pull_request(9))
                match = re.fullmatch(repo + r"/pullrequests/(\d+)(/merge)?", path.split("?")[0])
                if match:
                    number, merge = int(match.group(1)), bool(match.group(2))
                    state = {7: "DECLINED", 10: "MERGED"}.get(number, "OPEN")
                    if number == 8 and not merge and api.reads_after_merge(8) >= 2:
                        state = "MERGED"  # the host finished the merge a moment after its answer
                    if not merge:
                        done = dict(pull_request(number, state), merge_commit={"hash": MERGE_HASH}) \
                            if state == "MERGED" else pull_request(number, state)
                        return self.answer(200, done)
                    if number in (8, 11):  # 202: accepted, finished later by a task; no merge commit in the body
                        return self.answer(202, {"type": "task_status"})
                    if number == 5:
                        merged = dict(pull_request(5, "MERGED"), merge_commit={"hash": MERGE_HASH})
                        return self.answer(200, merged)
                    return self.answer(400, {"type": "error", "error": {"message": "There are merge conflicts."}})
                return self.answer(404, {"type": "error", "error": {"message": f"no route {path}"}})

            def do_GET(self):
                self.handle_any("GET")

            def do_POST(self):
                self.handle_any("POST")

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/2.0"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def calls(self, method, fragment):
        return [r for r in self.requests if r[0] == method and fragment in r[1]]

    def reads_after_merge(self, number):
        """How many reads of the PR came after its merge POST (the request being answered counts)."""
        seen = [i for i, r in enumerate(self.requests) if r[0] == "POST" and r[1].endswith(f"/{number}/merge")]
        if not seen:
            return 0
        return len([r for r in self.requests[seen[0]:] if r[0] == "GET" and r[1].split("?")[0].endswith(f"/pullrequests/{number}")])


class BbCase(HarnessTestCase):
    def setUp(self):
        super().setUp()
        self.api = StubApi()
        self.addCleanup(self.api.close)
        self.repo = self.tmp / "app"
        (self.repo / ".claude" / "harness").mkdir(parents=True)
        self.git(self.repo, "init", "-q", "-b", "feat/invoice-export")
        self.profile("default_branch: main\n")
        self.bb_env = dict(
            self.env,
            BITBUCKET_API_URL=self.api.url,
            BITBUCKET_API_TOKEN="ATATT" + "x" * 30,
            BITBUCKET_EMAIL="test@example.com",
            BITBUCKET_REPO="acme/app",
        )

    def profile(self, text):
        (self.repo / ".claude" / "harness" / "profile.yaml").write_text(text)

    def bb(self, *args):
        return subprocess.run([sys.executable, str(BB), *args], cwd=str(self.repo), env=self.bb_env,
                              capture_output=True, text=True, timeout=60)


class PullRequestTest(BbCase):
    def test_no_reviewers_on_bitbucket_and_github(self):
        body = self.tmp / "pr.md"
        body.write_text("## TL;DR\n\nInvoices export as CSV.\n")

        # The profile says `pr_reviewers: none`: `bb pr create` sends no reviewer and never asks
        # the host for the default ones, with `--no-reviewers` as the skill passes it, and without.
        self.profile("default_branch: main\npr_reviewers: none\n")
        for extra in (["--no-reviewers"], []):
            with self.subTest(args=extra):
                self.api.requests.clear()
                proc = self.bb("pr", "create", "--title", "feat(export): invoices as CSV", "--body-file", str(body), *extra)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                created = self.api.calls("POST", "/pullrequests")
                self.assertEqual(len(created), 1)
                self.assertEqual(created[0][2]["reviewers"], [])
                self.assertEqual(self.api.calls("GET", "effective-default-reviewers"), [])

        # `pr_reviewers: default` (or absent): the repository's default reviewers minus the author.
        self.profile("default_branch: main\npr_reviewers: default\n")
        self.api.requests.clear()
        proc = self.bb("pr", "create", "--title", "feat(export): invoices as CSV", "--body-file", str(body))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.api.calls("POST", "/pullrequests")[0][2]["reviewers"], [{"uuid": REVIEWER}])

        # The skill passes `--no-reviewers` on Bitbucket and no `--reviewer` on GitHub when the
        # profile says none.
        assert_sentence(self, OPEN_PR / "SKILL.md", r"`profile\.pr_reviewers`", r"`none`", r"`--no-reviewers`",
                        r"Bitbucket", r"GitHub", r"no `--reviewer`")
        bitbucket = (OPEN_PR / "references" / "vcs-bitbucket.md").read_text(encoding="utf-8")
        create = next(line for line in bitbucket.splitlines() if line.startswith("| create"))
        self.assertIn("--no-reviewers", create)
        self.assertIn("pr_reviewers", create)
        github = (OPEN_PR / "references" / "vcs-github.md").read_text(encoding="utf-8")
        create = next(line for line in github.splitlines() if line.startswith("| create"))
        self.assertRegex(create, r"`profile\.pr_reviewers` is `none`.*never .*`--reviewer`")
        self.assertNotRegex(create.split("`profile.pr_reviewers`")[0], r"gh pr create [^`]*--reviewer")
        # The key is declared with its default.
        schema = (REPO_ROOT / "profile.schema.yaml").read_text(encoding="utf-8")
        self.assertRegex(schema, r"(?m)^  pr_reviewers:\n    type: enum\n    values: \[default, none\]\n")

    def test_bb_pr_merge_prints_the_commit_or_exits_1(self):
        # A mergeable PR: the merge commit on stdout, exit 0.
        proc = self.bb("pr", "merge", "5")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.strip(), MERGE_HASH)
        merges = self.api.calls("POST", "/pullrequests/5/merge")
        self.assertEqual(len(merges), 1)
        self.assertNotIn("merge_strategy", merges[0][2] or {})

        # `--strategy` is sent as the host's merge strategy.
        proc = self.bb("pr", "merge", "5", "--strategy", "squash")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.api.calls("POST", "/pullrequests/5/merge")[-1][2]["merge_strategy"], "squash")

        # Not mergeable: the host refuses (conflicts), or the PR is no longer open. Exit 1, no commit.
        for number in ("6", "7"):
            with self.subTest(pr=number):
                proc = self.bb("pr", "merge", number)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertEqual(proc.stdout.strip(), "")
                self.assertIn("not mergeable", proc.stderr)
        self.assertEqual(self.api.calls("POST", "/pullrequests/7/merge"), [])

        # A merge the host finishes a moment later (202, no commit in the answer): the PR is polled
        # for a bounded time and the commit printed once it is MERGED.
        self.bb_env.update(BB_MERGE_WAIT_SECONDS="10", BB_MERGE_POLL_SECONDS="0.1")
        proc = self.bb("pr", "merge", "8")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.strip(), MERGE_HASH)
        self.assertEqual(len(self.api.calls("POST", "/pullrequests/8/merge")), 1)

        # A merge that never finishes inside the wait: exit 1, "not merged yet", no commit.
        self.bb_env.update(BB_MERGE_WAIT_SECONDS="0.5")
        proc = self.bb("pr", "merge", "11")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.strip(), "")
        self.assertIn("not merged yet", proc.stderr)

        # A rerun after the merge went through: MERGED with its commit is success, and nothing is posted.
        proc = self.bb("pr", "merge", "10")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.strip(), MERGE_HASH)
        self.assertEqual(self.api.calls("POST", "/pullrequests/10/merge"), [])


# -- the after-PR answer ----------------------------------------------------------------------

# A fake Bitbucket-style client: `pipelines` from $FAKE_PR_STATE, `pr merge` fast-forwards the
# remote's main to HEAD and prints the commit. Every call is appended to $FAKE_LOG.
FAKE_BB = """#!{python}
import json, os, subprocess, sys
args = sys.argv[1:]
if args == ["--help"]:
    print("usage: bb {{pr,pipelines,auth}} ...")
    sys.exit(0)
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write("bb " + " ".join(args) + "\\n")
state = json.load(open(os.environ["FAKE_PR_STATE"]))
head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
if args[:1] == ["pipelines"] and "--steps" in args:
    print("COMPLETED\\tFAILED\\tunit tests")
elif args[:1] == ["pipelines"]:
    print("#12 " + state["pipeline"] + " feat/invoice-export " + head[:12])
elif args[:2] == ["pr", "merge"]:
    if not state.get("mergeable", True):
        sys.exit("not mergeable: conflicts")
    subprocess.run(["git", "push", "-q", "origin", "HEAD:refs/heads/main"], check=True)
    print(head)
else:
    sys.exit("fake bb: unexpected " + " ".join(args))
"""

# A fake `gh`: `run list` green for HEAD, `pr merge` fast-forwards main, `pr view` gives the commit.
FAKE_GH = """#!{python}
import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write("gh " + " ".join(args) + "\\n")
head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
if args[:2] == ["run", "list"]:
    print(json.dumps([{{"databaseId": 3, "headSha": head, "status": "completed", "conclusion": "success",
                       "workflowName": "ci"}}]))
elif args[:2] == ["pr", "merge"]:
    subprocess.run(["git", "push", "-q", "origin", "HEAD:refs/heads/main"], check=True)
    print("Merged pull request #" + args[2])
elif args[:2] == ["pr", "view"]:
    print(head)
else:
    sys.exit("fake gh: unexpected " + " ".join(args))
"""

# The remote records each pushed ref in the same log, so the order of merge and tag shows.
PRE_RECEIVE = """#!/bin/sh
while read old new ref; do
  echo "push $ref" >> "{log}"
done
"""


def run_profile(after_pr, sentence="merge and deploy when green", approved_by=None):
    text = VALID_RUN.replace("verify_rounds: 2", "verify_rounds: 1")
    lines = [f"after_pr: {after_pr}"]
    if after_pr != "stop":
        lines.append(f'after_pr_sentence: "{sentence}"')
    if approved_by:
        lines.append(f"approved_by: {approved_by}")
    return text.replace("unattended: own-test-records\n", "unattended: own-test-records\n" + "\n".join(lines) + "\n")


class AfterPrCase(HarnessTestCase):
    def setUp(self):
        super().setUp()
        self.log = self.tmp / "calls.log"
        self.log.write_text("")
        self.state = self.tmp / "pr-state.json"
        self.state.write_text(json.dumps({"pipeline": "COMPLETED SUCCESSFUL"}))

    def client(self, name, body):
        path = self.bin_dir / name
        path.write_text(body.format(python=sys.executable))
        path.chmod(0o755)
        return path

    def app(self, client="bb", subjects=("feat(export): invoices as CSV",), last_tag="v1.4.2", name=None, **profile):
        """A consumer at `last_tag` on main, its branch feat/invoice-export ahead by `subjects`, pushed."""
        cli = self.client(client, FAKE_BB if client == "bb" else FAKE_GH)
        vcs = "bitbucket" if client == "bb" else "github"
        name = name or f"app-{client}"
        repo = self.make_consumer(name=name, pr_cli=str(cli), vcs_host=vcs, **profile)
        self.remote = self.tmp / f"{name}-remote.git"
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text(PRE_RECEIVE.format(log=self.log))
        hook.chmod(0o755)
        if last_tag:
            self.git(repo, "tag", "-a", last_tag, "-m", last_tag)
            self.git(repo, "push", "-q", "origin", last_tag)
        self.git(repo, "checkout", "-q", "-b", "feat/invoice-export")
        for number, subject in enumerate(subjects):
            (repo / f"change-{number}.txt").write_text(subject + "\n")
            self.git(repo, "add", ".")
            self.git(repo, "commit", "-q", "-m", subject)
        self.git(repo, "push", "-q", "-u", "origin", "feat/invoice-export")
        self.log.write_text("")
        return repo

    def write_run(self, repo, text):
        folder = repo / ".specs" / "features" / "invoice-export"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "run.yaml").write_text(text)
        return folder / "run.yaml"

    def after_pr(self, repo, *args, run_text=None, timeout="5"):
        run_file = self.write_run(repo, run_text) if run_text is not None else None
        argv = [sys.executable, str(AFTER_PR), *args, "--root", str(repo)]
        if args and args[0] == "run":
            argv += ["--pr", "5", "--branch", "feat/invoice-export", "--timeout", timeout, "--interval", "0.2"]
            if run_file:
                argv += ["--run", str(run_file)]
        env = dict(self.env, FAKE_LOG=str(self.log), FAKE_PR_STATE=str(self.state))
        return subprocess.run(argv, cwd=str(repo), env=env, capture_output=True, text=True, timeout=120)

    def calls(self):
        return [line for line in self.log.read_text().splitlines() if line]

    def remote_tags(self):
        return self.git(self.remote, "tag", "--list").stdout.split()

    def remote_main(self):
        return self.git(self.remote, "rev-parse", "main").stdout.strip()

    def index_of(self, calls, prefix):
        found = [i for i, line in enumerate(calls) if line.startswith(prefix)]
        self.assertTrue(found, f"no call starting with {prefix!r} in {calls}")
        return found[0]


class AfterPrTest(AfterPrCase):
    def test_merge_when_green_merges_and_stops(self):
        for client, merge in (("bb", "bb pr merge 5"), ("gh", "gh pr merge 5")):
            with self.subTest(client=client):
                repo = self.app(client, rollout_tag_pattern="vX.Y.Z")
                head = self.git(repo, "rev-parse", "HEAD").stdout.strip()
                proc = self.after_pr(repo, "run", run_text=run_profile("merge-when-green"))
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                calls = self.calls()
                self.assertLess(self.index_of(calls, f"{client} " + ("pipelines" if client == "bb" else "run list")),
                                self.index_of(calls, merge))
                self.assertEqual(self.remote_main(), head)
                # It stops after the merge: no tag, and no production step is announced.
                self.assertEqual(self.remote_tags(), ["v1.4.2"])
                self.assertFalse([c for c in calls if c.startswith("push refs/tags/")])
                last = proc.stdout.strip().splitlines()[-1]
                self.assertTrue(last.startswith("next: stop"), last)
                self.assertNotIn("production", last)

        # A red pipeline: nothing is merged, exit 1.
        repo = self.app("bb", name="app-red", rollout_tag_pattern="vX.Y.Z")
        main_before = self.remote_main()
        self.state.write_text(json.dumps({"pipeline": "COMPLETED FAILED"}))
        proc = self.after_pr(repo, "run", run_text=run_profile("merge-when-green"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertFalse([c for c in self.calls() if c.startswith("bb pr merge")])
        self.assertEqual(self.remote_main(), main_before)

    def test_merge_and_deploy_waits_merges_tags_then_rolls_out(self):
        repo = self.app("bb", rollout_tag_pattern="vX.Y.Z", rollout_tag_bump="conventional")
        head = self.git(repo, "rev-parse", "HEAD").stdout.strip()

        # The pipeline is still running: it waits, and merges nothing before its timeout (exit 3).
        self.state.write_text(json.dumps({"pipeline": "IN_PROGRESS"}))
        proc = self.after_pr(repo, "run", run_text=run_profile("merge-and-deploy"), timeout="1")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertFalse([c for c in self.calls() if not c.startswith("bb pipelines")])
        self.assertEqual(self.remote_tags(), ["v1.4.2"])

        # Green: wait, merge, push the tag, then the production steps of cdv-rollout, in that order.
        self.log.write_text("")
        self.state.write_text(json.dumps({"pipeline": "COMPLETED SUCCESSFUL"}))
        proc = self.after_pr(repo, "run", run_text=run_profile("merge-and-deploy"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        calls = self.calls()
        wait = self.index_of(calls, "bb pipelines")
        merge = self.index_of(calls, "bb pr merge 5")
        merged = self.index_of(calls, "push refs/heads/main")
        tag = self.index_of(calls, "push refs/tags/v1.5.0")
        self.assertLess(wait, merge)
        self.assertLess(merge, merged)
        self.assertLess(merged, tag)
        self.assertEqual(sorted(self.remote_tags()), ["v1.4.2", "v1.5.0"])
        self.assertEqual(self.git(self.remote, "rev-parse", "v1.5.0^{commit}").stdout.strip(), head)
        self.assertEqual(self.git(self.remote, "cat-file", "-t", "v1.5.0").stdout.strip(), "tag")  # annotated
        out = proc.stdout.strip().splitlines()
        self.assertLess(next(i for i, l in enumerate(out) if "v1.5.0" in l),
                        next(i for i, l in enumerate(out) if l.startswith("next:")))
        self.assertRegex(out[-1], r"^next: the production steps of `?cdv-rollout`?")

        # The skill says when to call it: cdv-rollout runs `after_pr.py run` on a merge answer.
        assert_sentence(self, ROLLOUT_SKILL, r"`after_pr\.py run`", r"`merge-when-green`", r"`merge-and-deploy`")
        assert_sentence(self, ROLLOUT_SKILL, r"`next:`", r"production steps", r"Step 2")

    def test_missing_tag_pattern_stops_at_the_merge(self):
        repo = self.app("bb")  # the profile has no rollout_tag_pattern
        head = self.git(repo, "rev-parse", "HEAD").stdout.strip()
        proc = self.after_pr(repo, "run", run_text=run_profile("merge-and-deploy"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.remote_main(), head)  # merged
        self.assertEqual(self.remote_tags(), ["v1.4.2"])  # no tag
        self.assertFalse([c for c in self.calls() if c.startswith("push refs/tags/")])
        last = proc.stdout.strip().splitlines()[-1]
        self.assertRegex(last, r"^next: stop at the merge")
        self.assertIn("rollout_tag_pattern", last)
        self.assertNotRegex(last, r"production steps of")

        # `after_pr: stop` (and a run profile without the key): nothing is waited on or merged.
        for text in (run_profile("stop"), VALID_RUN):
            with self.subTest(after_pr=("stop" if "after_pr" in text else "absent")):
                self.log.write_text("")
                before = self.remote_main()
                proc = self.after_pr(repo, "run", run_text=text)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(self.calls(), [])
                self.assertEqual(self.remote_main(), before)
                self.assertRegex(proc.stdout.strip().splitlines()[-1], r"^next: stop .*open pull request")

        # The kickoff: with `stop` the run ends at the open pull request; the merge values come only
        # from the developer's sentence, and a run a judge approved is always `stop`.
        assert_sentence(self, KICKOFF_SKILL, r"`after_pr: stop`", r"ends at the open pull request")
        assert_sentence(self, KICKOFF_SKILL, r"`merge-when-green`", r"`merge-and-deploy`", r"developer's (own )?sentence",
                        r"judge", r"always `stop`")

    def test_next_tag_follows_the_pattern_and_the_bump(self):
        # vX.Y.Z, last v1.4.2, a feat in range -> v1.5.0 (pattern and bump read from the profile).
        repo = self.app("bb", subjects=("fix(export): quote commas", "feat(export): invoices as CSV"),
                        rollout_tag_pattern="vX.Y.Z", rollout_tag_bump="conventional")
        proc = self.after_pr(repo, "next-tag")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.strip(), "v1.5.0")

        # Only fix commits -> v1.4.3.
        self.git(repo, "checkout", "-q", "-b", "fix-only", "v1.4.2")
        for subject in ("fix(export): quote commas", "fix: trim the header"):
            (repo / "fix.txt").write_text(subject + "\n")
            self.git(repo, "add", ".")
            self.git(repo, "commit", "-q", "-m", subject)
        proc = self.after_pr(repo, "next-tag")
        self.assertEqual(proc.stdout.strip(), "v1.4.3", proc.stderr)

        # Pattern X.Y.Z: no `v`, and tags of another shape do not count.
        self.git(repo, "tag", "-a", "1.4.2", "-m", "1.4.2", "v1.4.2")
        self.git(repo, "tag", "-a", "v9.9.9", "-m", "v9.9.9", "v1.4.2")
        proc = self.after_pr(repo, "next-tag", "--pattern", "X.Y.Z")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.strip(), "1.4.3")
        proc = self.after_pr(repo, "next-tag", "--pattern", "X.Y.Z", "--bump", "minor")
        self.assertEqual(proc.stdout.strip(), "1.5.0")

        # The plan fixes minor on a `feat` and patch otherwise. `next-tag` only prints what a breaking
        # change would make (the major); `run` never pushes it under `conventional` (below).
        (repo / "break.txt").write_text("x\n")
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-q", "-m", "feat(export)!: drop the XLS export")
        proc = self.after_pr(repo, "next-tag", "--pattern", "X.Y.Z")
        self.assertEqual(proc.stdout.strip(), "2.0.0")
        # A pattern with no X.Y.Z or an unknown bump exits 2.
        for bad in (["--pattern", "release"], ["--pattern", "X.Y.Z", "--bump", "sideways"]):
            with self.subTest(args=bad):
                self.assertEqual(self.after_pr(repo, "next-tag", *bad).returncode, 2)

        # A range with a breaking change (`type!:` or a `BREAKING CHANGE:` footer) under `conventional`:
        # `run` merges and stops, the next line says a major bump is the developer's decision, no tag.
        for number, subject in enumerate(("fix(api)!: drop the old field", "fix(api): rename a field\n\nBREAKING CHANGE: the field is gone")):
            with self.subTest(breaking=subject.splitlines()[0]):
                repo = self.app("bb", subjects=(subject,), name=f"app-major-{number}",
                                rollout_tag_pattern="vX.Y.Z", rollout_tag_bump="conventional")
                head = self.git(repo, "rev-parse", "HEAD").stdout.strip()
                proc = self.after_pr(repo, "run", run_text=run_profile("merge-and-deploy"))
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(self.remote_main(), head)  # merged
                self.assertEqual(self.remote_tags(), ["v1.4.2"])  # no tag
                self.assertFalse([c for c in self.calls() if c.startswith("push refs/tags/")])
                last = proc.stdout.strip().splitlines()[-1]
                self.assertRegex(last, r"^next: stop at the merge - .*major bump.*developer's decision")
                self.assertNotRegex(last, r"production steps of")
        # A feat or a fix without a break still tags unattended (minor, patch): the same run as above.
        repo = self.app("bb", subjects=("fix(api): trim a field",), name="app-patch",
                        rollout_tag_pattern="vX.Y.Z", rollout_tag_bump="conventional")
        proc = self.after_pr(repo, "run", run_text=run_profile("merge-and-deploy"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(sorted(self.remote_tags()), ["v1.4.2", "v1.4.3"])

        # Both keys are declared in the schema with their default.
        schema = (REPO_ROOT / "profile.schema.yaml").read_text(encoding="utf-8")
        self.assertRegex(schema, r"(?m)^  rollout_tag_pattern:\n    type: string\n")
        self.assertRegex(schema, r"(?m)^  rollout_tag_bump:\n    type: enum\n    values: \[conventional, patch, minor, major\]\n")

    def test_rollout_offers_the_run_worktree_cleanup(self):
        assert_sentence(self, ROLLOUT_SKILL, r"after the merge", r"offer", r"run's own worktree",
                        r"`harness worktrees", r"--worktree")
        assert_sentence(self, ROLLOUT_SKILL, r"`--remove`", r"developer's yes")


# -- the card on the merge path (criteria 30, 31, 34 of the usage review release) -----------------

# A fake `card_contract.py`: `check <card> --moment <m> --after <time>` exits 0 once $FAKE_CARD lists
# that moment, else prints the finding and exits 1. Every call is appended to $FAKE_LOG. The test of
# the deployed moment runs the real checker instead (`real_checker`): this fake tells the two moments
# apart, which a card's status cannot.
FAKE_CHECK = """import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write("card_contract " + " ".join(args) + "\\n")
moment = args[args.index("--moment") + 1]
if moment in json.load(open(os.environ["FAKE_CARD"])):
    sys.exit(0)
print("moment: the status is 'Code Review', before the " + moment + " moment. Run the moment on " + args[1])
sys.exit(1)
"""
CARD = "APP-7"


class AfterPrCardTest(AfterPrCase):
    """`after_pr.py` run from a copy of the skills tree whose card checker is the fake above, in a
    repository that keeps Notion cards: nothing reaches Notion."""

    def setUp(self):
        super().setUp()
        tree = self.tmp / "skills"
        for skill in ("cdv-rollout", "cdv-kickoff", "cdv-finalize"):
            shutil.copytree(REPO_ROOT / "skills" / skill / "scripts", tree / skill / "scripts")
        fake = tree / "cdv-notion-ticket" / "scripts" / "card_contract.py"
        fake.parent.mkdir(parents=True)
        fake.write_text(FAKE_CHECK)
        self.script = tree / "cdv-rollout" / "scripts" / "after_pr.py"
        self.card = self.tmp / "card.json"
        self.card.write_text("[]")
        self.page = self.tmp / "state" / "cdv-harness" / "runs.json"

    def run_it(self, repo, *extra, after="merge-and-deploy"):
        run_file = self.write_run(repo, run_profile(after))
        argv = [sys.executable, str(self.script), "run", "--root", str(repo), "--pr", "5", "--branch", "feat/invoice-export",
                "--timeout", "5", "--interval", "0.2", "--run", str(run_file), *extra]
        env = dict(self.env, FAKE_LOG=str(self.log), FAKE_PR_STATE=str(self.state), FAKE_CARD=str(self.card),
                   XDG_STATE_HOME=str(self.tmp / "state"))
        return subprocess.run(argv, cwd=str(repo), env=env, capture_output=True, text=True, timeout=120)

    def last(self, proc):
        return proc.stdout.strip().splitlines()[-1]

    def waiting(self):
        return json.loads(self.page.read_text())["runs"][0]["waiting"]

    def count(self, prefix):
        return len([c for c in self.calls() if c.startswith(prefix)])

    def test_a_merge_owes_the_merged_moment_and_exits_4_until_the_check_passes(self):
        repo = self.app("bb", ticket_system="notion", rollout_tag_pattern="vX.Y.Z")
        head = self.git(repo, "rev-parse", "HEAD").stdout.strip()

        # The call that merges names the moment and exits 4; the status page shows `waiting: card`.
        proc = self.run_it(repo, "--card", CARD, after="merge-when-green")
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertEqual(self.remote_main(), head)
        self.assertRegex(self.last(proc), rf"^next: card - #5 is merged: run the merged or deployed moment of "
                                          rf"cdv-notion-ticket \(merged\) on {CARD}, then run `after_pr\.py run` again")
        self.assertIn(f"card_contract.py check {CARD} --moment merged", self.last(proc))
        self.assertEqual(self.waiting(), "card")

        # The card not written yet: exit 4 again with the check's finding, and nothing is merged twice.
        proc = self.run_it(repo, after="merge-when-green")  # the card is kept from the first call
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertIn("card: moment: the status is 'Code Review'", proc.stdout)
        self.assertRegex(self.last(proc), r"^next: card - .*\(merged\)")
        self.assertEqual(self.count("bb pr merge"), 1)
        self.assertEqual(self.count("bb pipelines"), 1)
        self.assertEqual(self.count(f"card_contract check {CARD} --moment merged --after 20"), 1)  # the time of the merge
        self.assertEqual(self.waiting(), "card")

        # The moment written: the check exits 0, the run goes on to its end and waits for nothing.
        self.card.write_text('["merged"]')
        proc = self.run_it(repo, after="merge-when-green")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(f"card: {CARD} holds the merged moment", proc.stdout)
        self.assertRegex(self.last(proc), r"^next: stop - merged #5")
        self.assertEqual(self.count("bb pr merge"), 1)
        self.assertEqual(self.waiting(), "")
        self.assertEqual(self.remote_tags(), ["v1.4.2"])

    def real_checker(self, status):
        """Put the real `card_contract.py` in the tree, over a fake Notion kept in a JSON file that
        holds one task card at `status`; returns the card's id. `self.write_card` rewrites the card."""
        scripts = self.script.parents[2] / "cdv-notion-ticket" / "scripts"
        for name in ("card_contract.py", "card-contract.json"):
            shutil.copy2(cf.CHECKER.parent / name, scripts / name)
        home = self.tmp / "notion-home"
        (home / ".config" / "cdv-notion").mkdir(parents=True)
        (home / ".config" / "cdv-notion" / "config.json").write_text(json.dumps({"me": cf.ME}))
        self.notion_state = self.tmp / "notion-state.json"
        cf.write_fake_client(self.script.parents[2] / "cdv-notion" / "scripts" / "notion", self.notion_state, home)
        self.notion = cf.CardNotion()
        self.page_built, _ = cf.task(7, "", status=status, created=cf.CREATED)
        self.notion.add(self.page_built, "")
        cf.save_state(self.notion, self.notion_state)
        self.env = dict(self.env, NOTION_API_TOKEN=cf.TOKEN)
        return self.page_built["id"]

    def write_card(self, status, edited):
        self.page_built["properties"]["Status"]["status"]["name"] = status
        self.page_built["last_edited_time"] = edited.strftime("%Y-%m-%dT%H:%M:00.000Z")  # to the minute, as Notion keeps it
        cf.save_state(self.notion, self.notion_state)

    def kept(self, repo):
        return json.loads((repo / ".specs" / "features" / "invoice-export" / "after-pr.json").read_text())

    def owed_at(self, repo):
        return datetime.datetime.fromisoformat(self.kept(repo)["owed_at"].replace("Z", "+00:00"))

    def test_a_deploy_owes_the_deployed_moment_and_exits_4_until_the_check_passes(self):
        # The real checker over a fake Notion: by its status alone a card at 'Rollout' holds both
        # moments, so each one passes only once the card was edited after its event.
        repo = self.app("bb", ticket_system="notion", rollout_tag_pattern="vX.Y.Z", rollout_tag_bump="conventional")
        card = self.real_checker(status="Code Review")
        minute = datetime.timedelta(minutes=1)

        # Merged: the tag waits for the merged moment, and the call names the time of the merge.
        proc = self.run_it(repo, "--card", card)
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertEqual(self.remote_tags(), ["v1.4.2"])
        merged_at = self.owed_at(repo)
        self.assertIn(f"card_contract.py check {card} --moment merged --after {self.kept(repo)['owed_at']}", self.last(proc))
        proc = self.run_it(repo)
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertIn("card: moment: the status is 'Code Review', before the merged moment", proc.stdout)
        self.assertEqual(self.remote_tags(), ["v1.4.2"])

        # A card already at 'Rollout', last edited before the merge: the merged moment is still owed.
        self.write_card("Rollout", merged_at - 5 * minute)
        proc = self.run_it(repo)
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertIn("not after the merged event", proc.stdout)
        self.assertEqual(self.remote_tags(), ["v1.4.2"])

        # The merge was ten minutes ago and the merged moment was written five minutes after it:
        # the tag is pushed, and that call names the deployed moment and exits 4.
        merged_at -= 10 * minute
        (repo / ".specs" / "features" / "invoice-export" / "after-pr.json").write_text(
            json.dumps(dict(self.kept(repo), owed_at=merged_at.strftime("%Y-%m-%dT%H:%M:%SZ"))))
        self.write_card("Rollout", merged_at + 5 * minute)
        proc = self.run_it(repo)
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertIn(f"card: {card} holds the merged moment", proc.stdout)
        self.assertEqual(sorted(self.remote_tags()), ["v1.4.2", "v1.5.0"])
        self.assertRegex(self.last(proc), rf"^next: card - v1\.5\.0 is pushed; when the deploy it starts has ended: run the "
                                          rf"merged or deployed moment of cdv-notion-ticket \(deployed\) on {card}")
        self.assertNotIn("production steps", proc.stdout)
        self.assertEqual(self.waiting(), "card")  # the deploy ended without the card moment
        tagged_at = self.owed_at(repo)
        self.assertGreater(tagged_at, merged_at + 5 * minute)

        # The card holds the merged moment and nothing since the tag: exit 4, no second tag, no production step.
        proc = self.run_it(repo)
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertIn("not after the deployed event", proc.stdout)
        self.assertRegex(self.last(proc), r"^next: card - .*\(deployed\)")
        self.assertNotIn("production steps", proc.stdout)
        self.assertEqual(self.count("push refs/tags/"), 1)

        # Written after the tag: the production steps follow, and the page waits for nothing.
        self.write_card("Rollout", tagged_at + 2 * minute)
        proc = self.run_it(repo)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(f"card: {card} holds the deployed moment", proc.stdout)
        self.assertRegex(self.last(proc), r"^next: the production steps of `?cdv-rollout`?")
        self.assertEqual(self.count("push refs/tags/"), 1)
        self.assertEqual(self.count("bb pr merge"), 1)
        self.assertEqual(self.waiting(), "")

    def test_a_run_with_no_card_owes_no_moment(self):
        # The repository keeps Notion cards and the run names none: exit 2 before anything is merged.
        repo = self.app("bb", ticket_system="notion", rollout_tag_pattern="vX.Y.Z")
        before = self.remote_main()
        proc = self.run_it(repo)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("--card", proc.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.remote_main(), before)

        # `--card none`: the pull request was opened without a card; merge and tag in one call, no check.
        proc = self.run_it(repo, "--card", "none")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(sorted(self.remote_tags()), ["v1.4.2", "v1.5.0"])
        self.assertRegex(self.last(proc), r"^next: the production steps")
        self.assertEqual(self.count("card_contract"), 0)
        self.assertFalse(self.page.exists())

        # A repository whose tickets are not Notion cards: no `--card` is asked and nothing is checked.
        repo = self.app("bb", name="app-other", rollout_tag_pattern="vX.Y.Z")
        self.log.write_text("")
        proc = self.run_it(repo, "--card", CARD)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.count("card_contract"), 0)

    def test_card_skip_goes_on_with_its_reason_and_another_pull_request_starts_again(self):
        repo = self.app("bb", ticket_system="notion", rollout_tag_pattern="vX.Y.Z")
        self.assertEqual(self.run_it(repo, "--card", CARD, after="merge-when-green").returncode, 4)
        proc = self.run_it(repo, "--card-skip", "the status waits for web #7", after="merge-when-green")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(f"card: the merged moment of {CARD} is left unwritten: the status waits for web #7", proc.stdout)
        self.assertEqual(self.count("card_contract"), 0)
        self.assertEqual(self.waiting(), "card skipped (merged)")  # the skip stays on the status page
        kept = json.loads((repo / ".specs" / "features" / "invoice-export" / "after-pr.json").read_text())
        self.assertEqual(kept["skipped"], {"merged": "the status waits for web #7"})

        # Every later call checks the card again and says the skip before its `next:` line.
        for _ in range(2):
            proc = self.run_it(repo, after="merge-when-green")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            lines = proc.stdout.strip().splitlines()
            self.assertEqual(lines[-2], f"card: skipped - the merged moment of {CARD} is still unwritten: "
                                        "the status waits for web #7")
            self.assertRegex(lines[-1], r"^next: stop - merged #5")
            self.assertEqual(self.waiting(), "card skipped (merged)")
        self.assertEqual(self.count(f"card_contract check {CARD} --moment merged --after 20"), 2)
        # Once the check passes for that moment the skip is over: said once, then no more.
        self.card.write_text('["merged"]')
        proc = self.run_it(repo, after="merge-when-green")
        self.assertIn(f"card: {CARD} now holds the merged moment that was skipped", proc.stdout)
        self.assertEqual(self.waiting(), "")
        proc = self.run_it(repo, after="merge-when-green")
        self.assertNotIn("skipped", proc.stdout)
        self.assertEqual(self.count("card_contract"), 3)
        self.assertEqual(self.waiting(), "")

        # What is kept is of pull request #5: a file left by another pull request is not this one's merge.
        (repo / ".specs" / "features" / "invoice-export" / "after-pr.json").write_text(json.dumps(dict(kept, pr=4)))
        proc = self.run_it(repo, "--card", CARD, after="merge-when-green")
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertEqual(self.count("bb pr merge"), 2)

        # A check that cannot run (no checker installed) is not a clean card.
        other = self.app("bb", name="app-broken", ticket_system="notion")
        self.assertEqual(self.run_it(other, "--card", CARD, after="merge-when-green").returncode, 4)
        (self.script.parents[2] / "cdv-notion-ticket" / "scripts" / "card_contract.py").unlink()
        proc = self.run_it(other, after="merge-when-green")
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertRegex(self.last(proc), r"^next: card - ")

    def test_a_skipped_moment_is_said_again_at_the_next_moment_the_card_owes(self):
        repo = self.app("bb", ticket_system="notion", rollout_tag_pattern="vX.Y.Z", rollout_tag_bump="conventional")
        self.assertEqual(self.run_it(repo, "--card", CARD).returncode, 4)
        # The merged moment is skipped: the tag is pushed and the deployed moment is owed.
        proc = self.run_it(repo, "--card-skip", "Notion cannot be reached")
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertEqual(self.waiting(), "card")
        # The deployed moment not written: exit 4, and the skipped one is said before the `next:` line.
        proc = self.run_it(repo)
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertIn(f"card: skipped - the merged moment of {CARD} is still unwritten: Notion cannot be reached", proc.stdout)
        self.assertRegex(self.last(proc), r"^next: card - .*\(deployed\)")
        # The deployed moment written, the merged one never seen: the run goes on, and the page keeps the skip.
        self.card.write_text('["deployed"]')
        proc = self.run_it(repo)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = proc.stdout.strip().splitlines()
        self.assertIn(f"card: skipped - the merged moment of {CARD} is still unwritten: Notion cannot be reached", lines)
        self.assertRegex(lines[-1], r"^next: the production steps")
        self.assertEqual(self.waiting(), "card skipped (merged)")

    def test_the_skills_send_the_run_from_exit_4_to_the_card_moment(self):
        assert_sentence(self, ROLLOUT_SKILL, r"`waiting: card skipped \(<moment>\)`", r"`card: skipped`",
                        r"until", r"check passes")
        assert_sentence(self, ROLLOUT_SKILL, r"exit `4`", r"merged or deployed moment of `cdv-notion-ticket`",
                        r"`after_pr\.py run` again", r"`card_contract\.py check <card> --moment <moment> --after <time>` exits `0`")
        assert_sentence(self, ROLLOUT_SKILL, r"`<time>`", r"edited after it", r"even when the status is already right")
        assert_sentence(self, ROLLOUT_SKILL, r"`--card <key or url>`", r"`--card none`", r"exits `2`", r"before it merges")
        assert_sentence(self, ROLLOUT_SKILL, r"`--card-skip <reason>`", r"only when", r"another repository", r"final report")
        assert_sentence(self, KICKOFF_SKILL, r"`waiting: card`", r"merge or (a )?deploy", r"`after_pr\.py run`", r"exit(s|ed) `4`")

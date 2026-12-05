import json
import random
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

from helpers import REPO_ROOT, HarnessTestCase

HOOKS = ["require-model", "prod-ssh", "suite-lock"]
PROD_HOST = "prod.example.invalid"
ROLE_LINES = ["role_builder: personal sonnet high", "role_verifier: personal opus high"]


class HookCase(HarnessTestCase):
    """A repository with the core hooks installed where sync puts them."""

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        hooks_dir = self.repo / ".claude" / "harness" / "hooks"
        hooks_dir.mkdir(parents=True)
        for path in (REPO_ROOT / "hooks").iterdir():
            if path.is_file() and not path.name.endswith(".pyc"):
                shutil.copy2(path, hooks_dir / path.name)
        self.hooks_dir = hooks_dir

    def write_profile(self, text):
        (self.repo / ".claude" / "harness" / "profile.yaml").write_text(text)

    def hook(self, name, payload):
        data = payload if isinstance(payload, str) else json.dumps(payload)
        proc = subprocess.run(
            [str(self.hooks_dir / name)], input=data, text=True, capture_output=True, cwd=str(self.repo), env=self.env
        )
        return proc

    def call(self, tool_name, tool_input):
        return {
            "session_id": "s1",
            "cwd": str(self.repo),
            "permission_mode": "bypassPermissions",
            "hook_event_name": "PreToolUse",
            "tool_name": tool_name,
            "tool_input": tool_input,
            "tool_use_id": "t1",
        }

    def bash(self, command):
        return self.call("Bash", {"command": command, "description": "x"})

    def assertBlocks(self, proc, *needles):
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        for needle in needles:
            self.assertIn(needle, proc.stderr)

    def assertAllows(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class RequireModelTest(HookCase):
    def setUp(self):
        super().setUp()
        self.write_profile(
            "repo_name: app\ndelegate_tool: mcp__orchestrator__delegate_task\n" + "\n".join(ROLE_LINES) + "\n"
        )

    def test_subagent_without_model_exits_2_with_the_role_table(self):
        for tool in ("Agent", "Task"):
            with self.subTest(tool=tool):
                proc = self.hook(
                    "require-model",
                    self.call(tool, {"description": "d", "prompt": "p", "subagent_type": "general-purpose"}),
                )
                self.assertBlocks(proc, *ROLE_LINES)
        empty = self.hook("require-model", self.call("Agent", {"prompt": "p", "model": ""}))
        self.assertBlocks(empty, *ROLE_LINES)

    def test_delegation_without_model_or_with_inherit_exits_2(self):
        tool = "mcp__orchestrator__delegate_task"
        for tool_input in (
            {"task": "build", "target": {"provider": "acct"}},
            {"task": "build", "target": {"provider": "acct", "model": "inherit"}},
            {"task": "build"},
        ):
            with self.subTest(tool_input=tool_input):
                self.assertBlocks(self.hook("require-model", self.call(tool, tool_input)), *ROLE_LINES)
        named = self.hook("require-model", self.call(tool, {"task": "b", "target": {"provider": "a", "model": "m-1"}}))
        self.assertAllows(named)
        other = self.hook("require-model", self.call("mcp__other__tool", {"x": 1}))
        self.assertAllows(other)

    def test_fork_and_named_model_exit_0(self):
        self.assertAllows(self.hook("require-model", self.call("Agent", {"prompt": "p", "subagent_type": "fork"})))
        self.assertAllows(
            self.hook("require-model", self.call("Agent", {"prompt": "p", "subagent_type": "Explore", "model": "sonnet"}))
        )
        self.assertAllows(self.hook("require-model", self.call("Task", {"prompt": "p", "model": "sonnet"})))

    def test_require_model_allows_only_a_type_whose_definition_fixes_the_model(self):
        def agent(subagent_type):
            return self.hook("require-model", self.call("Agent", {"prompt": "p", "subagent_type": subagent_type}))

        agents = self.repo / ".claude" / "agents"
        agents.mkdir(parents=True)
        # `Explore` has no definition file: blocked.
        self.assertFalse((agents / "Explore.md").exists())
        self.assertBlocks(agent("Explore"), *ROLE_LINES)
        # A definition that fixes `model: sonnet`: allowed, by file name and by frontmatter name.
        (agents / "reader.md").write_text("---\nname: reader\ndescription: reads\nmodel: sonnet\n---\n\nRead.\n")
        self.assertAllows(agent("reader"))
        (agents / "file-name.md").write_text("---\nname: named-type\nmodel: 'opus'\n---\n\nWork.\n")
        self.assertAllows(agent("named-type"))
        # `model: inherit`, an empty model, and no model line: blocked.
        for kind, line in (("inheritor", "model: inherit\n"), ("empty", "model:\n"), ("silent", "")):
            with self.subTest(definition=kind):
                (agents / f"{kind}.md").write_text(f"---\nname: {kind}\ndescription: x\n{line}---\n\nWork.\n")
                self.assertBlocks(agent(kind), *ROLE_LINES)
        # A definition at user level (the config dir under HOME) counts too.
        user_agents = self.home / ".claude" / "agents"
        user_agents.mkdir(parents=True)
        (user_agents / "user-type.md").write_text("---\nname: user-type\nmodel: haiku\n---\n")
        self.assertAllows(agent("user-type"))
        (user_agents / "user-inherit.md").write_text("---\nname: user-inherit\nmodel: inherit\n---\n")
        self.assertBlocks(agent("user-inherit"), *ROLE_LINES)


class ProdSshTest(HookCase):
    def setUp(self):
        super().setUp()
        self.write_profile(f"repo_name: app\nprod_hosts:\n  - {PROD_HOST}\n  - 203.0.113.7\n")

    def test_ssh_to_a_production_host_exits_2_naming_the_script(self):
        for command in (
            f"ssh {PROD_HOST} 'docker ps'",
            f"ssh deploy@{PROD_HOST} uptime",
            f"ssh -p 2222 -i ~/.ssh/key {PROD_HOST}",
            "ssh root@203.0.113.7 'ls /'",
            f"cd /tmp && ssh {PROD_HOST} true",
            f'bash -c "ssh {PROD_HOST} true"',
            f"echo $(ssh {PROD_HOST} hostname)",
            f"/usr/bin/ssh {PROD_HOST.upper()} true",
        ):
            with self.subTest(command=command):
                self.assertBlocks(self.hook("prod-ssh", self.bash(command)), ".claude/harness/bin/prod-read")

    def test_allowed_commands_exit_0(self):
        for command in (
            "ssh staging.example.invalid true",
            "docker build --ssh default .",
            f".claude/harness/bin/prod-read --probe probe.php",
            f"echo {PROD_HOST}",
            "git push origin feat/x",
        ):
            with self.subTest(command=command):
                self.assertAllows(self.hook("prod-ssh", self.bash(command)))
        self.write_profile("repo_name: app\nprod_hosts:\n")
        self.assertAllows(self.hook("prod-ssh", self.bash(f"ssh {PROD_HOST} true")))
        self.write_profile("repo_name: app\n")
        self.assertAllows(self.hook("prod-ssh", self.bash(f"ssh {PROD_HOST} true")))

    def test_prod_ssh_allows_prod_write_like_prod_read(self):
        # Every shape of a prod-read call that the hook lets through, it lets through for prod-write;
        # an argument that reads like an ssh to the host does not make either a free-form ssh.
        shapes = (
            "{script} --probe probe.php",
            "{script} --dry-run fix.php --folder .specs/features/x",
            "{script} --apply fix.php --folder .specs/features/x",
            "./{script} --dry-run fix.php",
            "/srv/app/{script} --apply fix.php",
            "cd /srv/app && {script} --dry-run fix.php",
            "{script} --dry-run ssh " + PROD_HOST,
        )
        for shape in shapes:
            for script in (".claude/harness/bin/prod-read", ".claude/harness/bin/prod-write"):
                with self.subTest(command=shape.format(script=script)):
                    self.assertAllows(self.hook("prod-ssh", self.bash(shape.format(script=script))))
        # A look-alike name is not the script, and an ssh beside the script is still refused.
        for command in (
            f".claude/harness/bin/prod-writer ssh {PROD_HOST}",
            f".claude/harness/bin/prod-write --apply fix.php; ssh {PROD_HOST} true",
        ):
            with self.subTest(blocked=command):
                self.assertBlocks(self.hook("prod-ssh", self.bash(command)), ".claude/harness/bin/prod-read",
                                  ".claude/harness/bin/prod-write")

    def test_prod_ssh_ignores_a_heredoc_to_a_file_and_blocks_one_fed_to_a_shell(self):
        body = f"Run this later:\nssh root@{PROD_HOST} 'docker ps'\nthen report.\n"
        to_file = (
            f"cat > notes.md <<EOF\n{body}EOF",
            f"cat <<'EOF' > notes.md\n{body}EOF",
            f"mkdir -p docs && cat >> docs/notes.md <<\"EOF\"\n{body}EOF\necho done",
            f"tee notes.md <<-EOF\n\t{body}\tEOF",
        )
        # A quoted delimiter expands nothing: the body is text even when it spells a substitution.
        substitution = f"now: $(ssh root@{PROD_HOST} uptime) and `ssh root@{PROD_HOST} uptime`\n"
        to_file += (
            f"cat > notes.md <<'EOF'\n{substitution}EOF",
            f"cat > notes.md <<\"EOF\"\n{substitution}EOF",
            f"cat > notes.md <<\\EOF\n{substitution}EOF",
            f"cat > notes.md <<EOF\ntoday is $(date) and `whoami`\nEOF",
        )
        for command in to_file:
            with self.subTest(allowed=command.splitlines()[0]):
                self.assertAllows(self.hook("prod-ssh", self.bash(command)))
        fed = (
            # An unquoted delimiter: bash runs the `$(...)` and backtick spans of the body, whatever the target.
            f"cat > notes.md <<EOF\nnow: $(ssh root@{PROD_HOST} uptime)\nEOF",
            f"cat > notes.md <<EOF\nnow: `ssh root@{PROD_HOST} uptime`\nEOF",
            f"cat > notes.md <<-EOF\n\tnow: $(echo a; ssh root@{PROD_HOST} uptime)\n\tEOF",
            f"tee notes.md <<EOF\nnow: $(ssh root@{PROD_HOST} uptime)\nEOF",
            # A process substitution as the target is a shell, not a file.
            f"cat > >(bash) <<'EOF'\nssh root@{PROD_HOST} uptime\nEOF",
            f"cat >>(bash) <<EOF\nssh root@{PROD_HOST} uptime\nEOF",
            f"tee >(sh) <<EOF\nssh root@{PROD_HOST} uptime\nEOF",
            f"cat > notes.md > >(bash) <<EOF\nssh root@{PROD_HOST} uptime\nEOF",
            f"bash <<EOF\nssh root@{PROD_HOST} uptime\nEOF",
            f"ssh {PROD_HOST} <<EOF\nuptime\nEOF",
            f"sh <<'EOF'\nssh root@{PROD_HOST} uptime\nEOF",
            f"cat <<EOF | bash\nssh root@{PROD_HOST} uptime\nEOF",
            f"cat <<EOF\nssh root@{PROD_HOST} uptime\nEOF",
            f"cat > notes.md <<EOF\nnotes\nEOF\nssh root@{PROD_HOST} uptime",
        )
        for command in fed:
            with self.subTest(blocked=command.splitlines()[0]):
                self.assertBlocks(self.hook("prod-ssh", self.bash(command)), ".claude/harness/bin/prod-read")


class SuiteLockTest(HookCase):
    def setUp(self):
        super().setUp()
        tag = random.randint(100000, 999999)
        self.test_cmd = f"sleep {tag}1"
        self.analysis_cmd = f"sleep {tag}2"
        self.write_profile(
            f"repo_name: app\ncmd_test_backend: {self.test_cmd}\ncmd_static_analysis: {self.analysis_cmd}\n"
            f"cmd_test_backend_filter: {self.test_cmd} --filter\n"
        )

    def start(self, command, cwd=None):
        proc = subprocess.Popen(command.split(), cwd=str(cwd or self.repo))
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def start_waiting(self, *args):
        """A process in the repository whose arguments carry `args`, as a test runner's would."""
        argv = [sys.executable, "-c", "import time; time.sleep(120)", *args]
        proc = subprocess.Popen(argv, cwd=str(self.repo))
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def test_full_suite_while_static_analysis_runs_exits_2(self):
        self.start(self.analysis_cmd)
        self.assertBlocks(self.hook("suite-lock", self.bash(self.test_cmd)), "static analysis")
        self.assertBlocks(self.hook("suite-lock", self.bash(f"cd src && {self.test_cmd} --parallel")))
        for command in (
            f"{self.test_cmd} 2>&1 | tail -50",
            f"{self.test_cmd} > out.txt",
            f"{self.test_cmd} >> out.txt 2> err.txt",
            f"{self.test_cmd} --processes 4 2>&1 | tee out.txt",
            f"{self.test_cmd} -c phpunit.xml",
            f"{self.test_cmd} --configuration phpunit.xml",
            f"{self.test_cmd} --log-junit report.xml",
            f"{self.test_cmd} --coverage-html build/coverage 2>&1 | tail -50",
            f"{self.test_cmd} --testdox-xml out.xml",
            f"{self.test_cmd} --some-future-report out/report.json",
            f"{self.test_cmd} --log-custom=build/report.log",
        ):
            with self.subTest(command=command):
                self.assertBlocks(self.hook("suite-lock", self.bash(command)), "static analysis")

    def test_static_analysis_while_full_suite_runs_exits_2(self):
        bare = self.start(self.test_cmd)
        self.assertBlocks(self.hook("suite-lock", self.bash(self.analysis_cmd)), "test suite")
        self.assertBlocks(self.hook("suite-lock", self.bash(f"{self.analysis_cmd} 2>&1 | tail -50")), "test suite")
        bare.kill()
        bare.wait()
        for options in (
            ["-c", "phpunit.xml"], ["--log-junit", "report.xml"], ["--coverage-html", "build/coverage"],
            ["--testdox-xml", "out.xml"],
        ):
            with self.subTest(running=options):
                suite = self.start_waiting(*self.test_cmd.split(), *options)
                self.assertBlocks(self.hook("suite-lock", self.bash(self.analysis_cmd)), "test suite")
                suite.kill()
                suite.wait()

    def test_a_profile_command_with_a_leading_cd_still_blocks_both_ways(self):
        self.write_profile(
            f"repo_name: app\ncmd_test_backend: cd . && {self.test_cmd}\n"
            f"cmd_static_analysis: cd . && {self.analysis_cmd}\n"
            f"cmd_test_backend_filter: cd . && {self.test_cmd} --filter\n"
        )
        analysis = self.start(self.analysis_cmd)
        self.assertBlocks(self.hook("suite-lock", self.bash(f"cd . && {self.test_cmd}")), "static analysis")
        self.assertBlocks(self.hook("suite-lock", self.bash(self.test_cmd)), "static analysis")
        self.assertAllows(self.hook("suite-lock", self.bash(f"cd . && {self.test_cmd} --filter=InvoiceTest")))
        analysis.kill()
        analysis.wait()
        suite = self.start(self.test_cmd)
        self.assertBlocks(self.hook("suite-lock", self.bash(f"cd . && {self.analysis_cmd}")), "test suite")
        self.assertBlocks(self.hook("suite-lock", self.bash(self.analysis_cmd)), "test suite")
        suite.kill()
        suite.wait()
        self.assertAllows(self.hook("suite-lock", self.bash(f"cd . && {self.analysis_cmd}")))

    def test_filtered_suite_or_nothing_running_exits_0(self):
        self.assertAllows(self.hook("suite-lock", self.bash(self.test_cmd)))
        self.assertAllows(self.hook("suite-lock", self.bash(self.analysis_cmd)))
        other = self.tmp / "other-repo"
        other.mkdir()
        self.start(self.analysis_cmd, cwd=other)
        self.assertAllows(self.hook("suite-lock", self.bash(self.test_cmd)))
        self.start(self.analysis_cmd)
        self.assertAllows(self.hook("suite-lock", self.bash(f"{self.test_cmd} --filter=InvoiceTest")))
        self.assertAllows(self.hook("suite-lock", self.bash(f"{self.test_cmd} tests/Feature/InvoiceTest.php")))
        self.assertAllows(self.hook("suite-lock", self.bash(f"{self.test_cmd} --filter InvoiceTest > out.txt")))
        self.assertAllows(self.hook("suite-lock", self.bash(f"{self.test_cmd} tests/Feature 2>&1 | tail -50")))
        self.assertAllows(self.hook("suite-lock", self.bash(f"{self.test_cmd} -c phpunit.xml tests/Feature/InvoiceTest.php")))
        self.assertAllows(self.hook("suite-lock", self.bash(f"{self.test_cmd} --log-junit report.xml --filter InvoiceTest")))
        self.assertAllows(self.hook("suite-lock", self.bash(f"{self.test_cmd} Tests/Unit/InvoiceTest::testTotal")))
        self.assertAllows(self.hook("suite-lock", self.bash(f"{self.test_cmd} --testdox-xml out.xml --filter InvoiceTest")))
        self.assertAllows(self.hook("suite-lock", self.bash(f"{self.test_cmd} tests/Unit")))
        (self.repo / "modules").mkdir()
        self.assertAllows(self.hook("suite-lock", self.bash(f"{self.test_cmd} modules")))
        self.assertAllows(self.hook("suite-lock", self.bash("git status")))


class FailOpenTest(HookCase):
    def blocking_inputs(self):
        return {
            "require-model": self.call("Agent", {"prompt": "p", "subagent_type": "general-purpose"}),
            "prod-ssh": self.bash(f"ssh {PROD_HOST} true"),
            "suite-lock": self.bash("sleep 1234561"),
        }

    def test_each_hook_exits_0_without_a_profile_or_json(self):
        profile = (
            f"repo_name: app\nprod_hosts:\n  - {PROD_HOST}\ncmd_test_backend: sleep 1234561\n"
            "cmd_static_analysis: sleep 1234562\n"
        )
        self.write_profile(profile)
        analysis = subprocess.Popen(["sleep", "1234562"], cwd=str(self.repo))
        self.addCleanup(analysis.wait)
        self.addCleanup(analysis.kill)
        inputs = self.blocking_inputs()
        for name in HOOKS:
            with self.subTest(hook=name, case="with a profile it blocks"):
                self.assertBlocks(self.hook(name, inputs[name]))
        for name in HOOKS:
            with self.subTest(hook=name, case="not JSON"):
                self.assertAllows(self.hook(name, "this is not json {"))
                self.assertAllows(self.hook(name, '["a list"]'))
        (self.repo / ".claude" / "harness" / "profile.yaml").unlink()
        for name in HOOKS:
            with self.subTest(hook=name, case="no profile"):
                self.assertAllows(self.hook(name, inputs[name]))

    def test_hooks_write_no_bytecode_beside_themselves(self):
        self.write_profile(f"repo_name: app\nprod_hosts:\n  - {PROD_HOST}\n")
        for name in HOOKS:
            self.hook(name, self.bash("true"))
        self.assertEqual(sorted(p.name for p in self.hooks_dir.iterdir() if p.is_dir()), [])


class CheckoutFreshTest(HarnessTestCase):
    """SessionStart hook installed per user (door 3): a main checkout on its default branch is
    fast-forwarded, a parked one gets one line, and nothing else is ever touched (criteria 15 to 18).
    Every repository is a temporary one with a local bare remote: nothing reaches the network."""

    HOOK = REPO_ROOT / "hooks" / "checkout-fresh"

    def setUp(self):
        super().setUp()
        self.origin = self.tmp / "origin.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.seed = self.tmp / "seed"
        self.git(self.tmp, "clone", "-q", str(self.origin), str(self.seed))
        self.publish("v0.5.0", {".claude/harness/profile.yaml": "repo_name: app\ndefault_branch: main\n",
                                "notes.txt": "one\n"})
        self.repo = self.clone("checkout")

    # -- fixtures -------------------------------------------------------------------------

    def lock(self, ref):
        return json.dumps({"schema": 1, "source": "https://example.com/acme/harness.git", "ref": ref}, indent=2) + "\n"

    def publish(self, ref=None, files=None, branch="main"):
        """One more commit on the remote's `branch`, with a lock at `ref` when one is given."""
        files = dict(files or {})
        if ref:
            files[".claude/harness.lock"] = self.lock(ref)
        if not files:
            files["notes.txt"] = f"{random.random()}\n"
        self.write_tree(self.seed, files)
        self.git(self.seed, "add", "-A")
        self.git(self.seed, "commit", "-q", "-m", f"chore: publish {ref or 'a change'}")
        self.git(self.seed, "push", "-q", "origin", f"HEAD:{branch}")

    def clone(self, name):
        path = self.tmp / name
        self.git(self.tmp, "clone", "-q", str(self.origin), str(path))
        return path

    def head(self, repo=None):
        return self.git(repo or self.repo, "rev-parse", "HEAD").stdout.strip()

    def remote_head(self, branch="main"):
        return self.git(self.origin, "rev-parse", branch).stdout.strip()

    def start(self, folder=None, payload=None, cwd=None, env=None):
        folder = folder or self.repo
        event = {"session_id": "s1", "hook_event_name": "SessionStart", "source": "startup", "cwd": str(folder)}
        data = json.dumps(event) if payload is None else payload
        return subprocess.run([str(self.HOOK)], input=data, text=True, capture_output=True,
                              cwd=str(cwd or folder), env=env or self.env)

    def one_line(self, proc):
        """The hook's single line; it always exits 0 with nothing on stderr."""
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr, "")
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 1, proc.stdout)
        self.assertTrue(lines[0].startswith("harness: app "), lines[0])
        return lines[0]

    def assertQuiet(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr, "")

    def break_remote(self, repo=None):
        self.git(repo or self.repo, "remote", "set-url", "origin", str(self.tmp / "gone.git"))

    # -- criterion 15 ---------------------------------------------------------------------

    def test_a_clean_checkout_on_its_default_branch_is_fetched_and_fast_forwarded(self):
        self.publish()
        self.publish("v0.6.0")
        before = self.head()
        self.assertNotEqual(self.git(self.repo, "rev-parse", "origin/main").stdout.strip(), self.remote_head())
        line = self.one_line(self.start())
        self.assertEqual(line, "harness: app fast-forwarded 2 commits to origin/main (harness v0.6.0)")
        self.assertNotEqual(self.head(), before)
        self.assertEqual(self.head(), self.remote_head())
        self.assertEqual(self.git(self.repo, "symbolic-ref", "--short", "HEAD").stdout.strip(), "main")
        self.assertEqual(self.status(self.repo), "")
        self.assertIn("v0.6.0", (self.repo / ".claude" / "harness.lock").read_text())
        # Current now: a second start changes nothing and says nothing.
        self.assertQuiet(self.start())
        self.assertEqual(self.head(), self.remote_head())
        # One commit: the count is the number of commits it moved.
        self.publish()
        self.assertEqual(self.one_line(self.start()),
                         "harness: app fast-forwarded 1 commits to origin/main (harness v0.6.0)")

    def test_untracked_files_only_still_fast_forward(self):
        (self.repo / "scratch.txt").write_text("mine\n")
        self.publish("v0.6.0")
        line = self.one_line(self.start())
        self.assertIn("fast-forwarded 1 commits to origin/main", line)
        self.assertEqual(self.head(), self.remote_head())
        self.assertEqual((self.repo / "scratch.txt").read_text(), "mine\n")

    def test_it_runs_from_a_subfolder_and_reads_the_folder_of_the_event(self):
        (self.repo / "sub" / "deeper").mkdir(parents=True)
        self.publish("v0.6.0")
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        # The event names the session's folder; the process may run somewhere else.
        line = self.one_line(self.start(folder=self.repo / "sub" / "deeper", cwd=elsewhere))
        self.assertIn("fast-forwarded 1 commits", line)
        self.assertEqual(self.head(), self.remote_head())
        # No usable event: the folder the hook runs in.
        self.publish()
        for payload in ("this is not json {", "", "[]", json.dumps({"cwd": str(self.tmp / "missing")})):
            with self.subTest(payload=payload):
                self.publish()
                line = self.one_line(self.start(folder=self.repo / "sub", payload=payload))
                self.assertIn("fast-forwarded", line)
                self.assertEqual(self.head(), self.remote_head())

    def test_the_default_branch_is_the_profile_s_then_the_remote_head(self):
        # The profile names `develop`: a checkout on `main` is then on another branch.
        self.publish(files={"x.txt": "x\n"}, branch="develop")
        self.git(self.seed, "reset", "-q", "--hard", "origin/main")
        self.git(self.repo, "fetch", "-q", "origin")
        (self.repo / ".claude" / "harness" / "profile.yaml").write_text("repo_name: app\ndefault_branch: develop\n")
        self.git(self.repo, "commit", "-q", "-am", "chore: develop is the default")
        before = self.head()
        line = self.one_line(self.start())
        self.assertIn("is on main, 1 commits behind origin/develop", line)
        self.assertEqual(self.head(), before)
        # No profile key: the remote's HEAD names it.
        other = self.clone("by-remote-head")
        (other / ".claude" / "harness" / "profile.yaml").write_text("repo_name: app\n")
        self.git(other, "commit", "-q", "-am", "chore: no default branch in the profile")
        self.git(other, "push", "-q", "origin", "main")
        self.git(self.seed, "pull", "-q", "origin", "main")
        self.publish("v0.6.0")
        self.assertEqual(self.git(other, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").stdout.strip(),
                         "origin/main")
        self.assertIn("fast-forwarded 1 commits to origin/main", self.one_line(self.start(folder=other)))

    # -- criterion 16 ---------------------------------------------------------------------

    def test_another_branch_changes_nothing_and_says_the_branch_the_distance_and_both_refs(self):
        self.git(self.repo, "checkout", "-q", "-b", "feat/parked")
        self.publish()
        self.publish("v0.6.0")
        before = self.head()
        line = self.one_line(self.start())
        self.assertEqual(line, "harness: app is on feat/parked, 2 commits behind origin/main; "
                               "harness v0.5.0, origin/main has v0.6.0; nothing changed")
        self.assertEqual(self.head(), before)
        self.assertEqual(self.git(self.repo, "symbolic-ref", "--short", "HEAD").stdout.strip(), "feat/parked")
        self.assertEqual(self.git(self.repo, "rev-parse", "main").stdout.strip(), before)
        self.assertIn("v0.5.0", (self.repo / ".claude" / "harness.lock").read_text())
        # It did fetch: the distance is measured against the remote as it is now.
        self.assertEqual(self.git(self.repo, "rev-parse", "origin/main").stdout.strip(), self.remote_head())

    def test_a_parked_branch_that_is_not_behind_still_gets_its_line(self):
        self.git(self.repo, "checkout", "-q", "-b", "feat/level")
        line = self.one_line(self.start())
        self.assertEqual(line, "harness: app is on feat/level, 0 commits behind origin/main; "
                               "harness v0.5.0, origin/main has v0.5.0; nothing changed")

    def test_a_detached_checkout_changes_nothing_and_says_so(self):
        self.git(self.repo, "checkout", "-q", "--detach", "HEAD")
        self.publish("v0.6.0")
        before = self.head()
        line = self.one_line(self.start())
        self.assertEqual(line, f"harness: app is detached at {before[:12]}, 1 commits behind origin/main; "
                               "harness v0.5.0, origin/main has v0.6.0; nothing changed")
        self.assertEqual(self.head(), before)
        self.assertNotEqual(self.git(self.repo, "symbolic-ref", "-q", "HEAD", check=False).returncode, 0)

    # -- criterion 17 ---------------------------------------------------------------------

    def test_a_tracked_file_modified_changes_nothing_and_gets_one_line(self):
        (self.repo / "notes.txt").write_text("edited here\n")
        # Not behind: nothing to say.
        self.assertQuiet(self.start())
        self.publish("v0.6.0", {"other.txt": "o\n"})
        before = self.head()
        line = self.one_line(self.start())
        self.assertEqual(line, "harness: app has tracked changes on main, 1 commits behind origin/main; "
                               "harness v0.5.0, origin/main has v0.6.0; nothing changed")
        self.assertEqual(self.head(), before)
        self.assertEqual((self.repo / "notes.txt").read_text(), "edited here\n")
        # A staged change counts as a tracked change too.
        self.git(self.repo, "add", "notes.txt")
        self.assertIn("has tracked changes on main", self.one_line(self.start()))
        self.assertEqual(self.head(), before)

    def test_a_failed_fetch_compares_with_the_last_fetched_ref_and_says_so(self):
        self.publish("v0.6.0")
        self.git(self.repo, "fetch", "-q", "origin")
        self.publish("v0.7.0")  # never fetched: the hook cannot see it
        self.break_remote()
        last_fetched = self.git(self.repo, "rev-parse", "origin/main").stdout.strip()
        line = self.one_line(self.start())
        self.assertEqual(line, "harness: app fast-forwarded 1 commits to origin/main (harness v0.6.0) "
                               "(the fetch failed: compared with origin/main as last fetched)")
        self.assertEqual(self.head(), last_fetched)
        self.assertNotEqual(self.head(), self.remote_head())
        # Level with the last fetched ref: nothing to say.
        self.assertQuiet(self.start())

    def test_a_failed_fetch_is_said_in_the_line_of_a_parked_checkout(self):
        self.publish("v0.6.0")
        self.git(self.repo, "fetch", "-q", "origin")
        self.publish("v0.7.0")
        for name, park in (("branch", ("checkout", "-q", "-b", "feat/parked")),
                           ("tracked change", None)):
            with self.subTest(case=name):
                repo = self.clone(f"offline-{name.split()[0]}")
                self.git(repo, "reset", "-q", "--hard", "HEAD~2")
                self.git(repo, "update-ref", "refs/remotes/origin/main", "HEAD@{1}~1")
                if park:
                    self.git(repo, *park)
                else:
                    (repo / "notes.txt").write_text("edited\n")
                self.break_remote(repo)
                before = self.head(repo)
                line = self.one_line(self.start(folder=repo))
                self.assertIn("1 commits behind origin/main; harness v0.5.0, origin/main has v0.6.0; nothing changed "
                              "(the fetch failed: compared with origin/main as last fetched)", line)
                self.assertEqual(self.head(repo), before)

    def test_a_fetch_that_does_not_answer_is_cut_at_five_seconds(self):
        self.publish("v0.6.0")
        self.git(self.repo, "fetch", "-q", "origin")
        self.git(self.repo, "remote", "set-url", "origin", "ssh://git.example.invalid/acme/app.git")
        marker = self.tmp / "transport-started"
        transport = self.bin_dir / "slow-transport"
        # No `exec`: the shell keeps the script's path in its command line, so `pgrep` below finds it
        # when the hook ended git alone and left the transport running.
        transport.write_text(f"#!/bin/sh\ntouch '{marker}'\nsleep 60\nexit 1\n")
        transport.chmod(0o755)
        env = dict(self.env, GIT_SSH_COMMAND=str(transport))
        started = time.monotonic()
        proc = self.start(env=env)
        elapsed = time.monotonic() - started
        self.assertTrue(marker.exists(), "the fetch was attempted")
        self.assertGreaterEqual(elapsed, 4.5)
        self.assertLess(elapsed, 12)
        line = self.one_line(proc)
        self.assertIn("fast-forwarded 1 commits to origin/main (harness v0.6.0)", line)
        self.assertIn("(the fetch failed: compared with origin/main as last fetched)", line)
        self.assertEqual(self.git(self.repo, "rev-parse", "origin/main").stdout.strip(), self.head())
        # The transport it started was ended with it.
        left = subprocess.run(["pgrep", "-f", str(transport)], capture_output=True, text=True)
        self.assertEqual(left.stdout.strip(), "")

    def test_the_repository_s_own_ssh_choice_is_the_one_the_fetch_uses(self):
        # `GIT_SSH_COMMAND` wins over `core.sshCommand` and `GIT_SSH` in git: the hook sets its own
        # only when none of the three is set. Each transport leaves a marker and fails.
        self.publish("v0.6.0")
        self.git(self.repo, "fetch", "-q", "origin")
        self.git(self.repo, "remote", "set-url", "origin", "ssh://git.example.invalid/acme/app.git")

        def transport(name):
            marker = self.tmp / f"{name}-used"
            script = self.bin_dir / name
            script.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n")
            script.chmod(0o755)
            return script, marker

        env = {k: v for k, v in self.env.items() if k not in ("GIT_SSH", "GIT_SSH_COMMAND")}
        configured, marker = transport("configured-ssh")
        self.git(self.repo, "config", "core.sshCommand", str(configured))
        self.one_line(self.start(env=env))
        self.assertTrue(marker.exists(), "the fetch did not use the repository's core.sshCommand")
        self.git(self.repo, "config", "--unset", "core.sshCommand")

        program, marker = transport("ssh-program")
        self.assertQuiet(self.start(env=dict(env, GIT_SSH=str(program))))  # already current: only the fetch ran
        self.assertTrue(marker.exists(), "the fetch did not use GIT_SSH")

        # With none of them the hook's own command runs: batch mode, and the 5 s connect limit.
        log = self.tmp / "ssh-args"
        (self.bin_dir / "ssh").write_text(f"#!/bin/sh\necho \"$@\" > '{log}'\nexit 1\n")
        (self.bin_dir / "ssh").chmod(0o755)
        self.assertQuiet(self.start(env=dict(env, PATH=f"{self.bin_dir}:{env['PATH']}")))
        self.assertIn("-o BatchMode=yes -o ConnectTimeout=5", log.read_text())

    def test_a_refused_fast_forward_prints_git_s_reason_and_changes_nothing(self):
        # Diverged: a commit here that the remote does not have.
        (self.repo / "local.txt").write_text("local\n")
        self.git(self.repo, "add", "local.txt")
        self.git(self.repo, "commit", "-q", "-m", "chore: a local commit")
        self.publish("v0.6.0")
        before = self.head()
        line = self.one_line(self.start())
        self.assertTrue(line.startswith("harness: app was not fast-forwarded to origin/main: "), line)
        self.assertRegex(line, r"(?i)fast-forward")
        self.assertIn("1 commits behind, nothing changed", line)
        self.assertEqual(self.head(), before)
        self.assertEqual(self.status(self.repo), "")

        # An untracked file the fast-forward would overwrite: git names it, and it stays.
        other = self.clone("overwrite")
        (other / "arrives.txt").write_text("mine, untracked\n")
        self.publish("v0.7.0", {"arrives.txt": "theirs\n"})
        before = self.head(other)
        line = self.one_line(self.start(folder=other))
        self.assertTrue(line.startswith("harness: app was not fast-forwarded to origin/main: "), line)
        self.assertIn("arrives.txt", line)
        self.assertEqual(self.head(other), before)
        self.assertEqual((other / "arrives.txt").read_text(), "mine, untracked\n")

    def test_a_linked_worktree_prints_nothing_and_is_not_touched(self):
        linked = self.tmp / "linked"
        self.git(self.repo, "worktree", "add", "-q", "-b", "feat/run", str(linked))
        self.publish("v0.6.0")
        before = self.head(linked)
        fetched = self.git(self.repo, "rev-parse", "origin/main").stdout.strip()
        self.assertQuiet(self.start(folder=linked))
        self.assertEqual(self.head(linked), before)
        # Nothing was fetched either: the linked worktree is the run's.
        self.assertEqual(self.git(self.repo, "rev-parse", "origin/main").stdout.strip(), fetched)
        # The main checkout beside it is still kept fresh.
        self.assertIn("fast-forwarded 1 commits", self.one_line(self.start()))

    # -- criterion 18 ---------------------------------------------------------------------

    def test_a_folder_that_is_not_a_checkout_prints_nothing(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        self.assertQuiet(self.start(folder=plain))
        self.assertEqual(list(plain.iterdir()), [])
        self.assertQuiet(self.start(folder=self.origin))  # a bare repository is no checkout
        # A repository with no remote.
        alone = self.tmp / "alone"
        alone.mkdir()
        self.git(alone, "init", "-q", "-b", "main")
        self.write_tree(alone, {".claude/harness.lock": self.lock("v0.5.0")})
        self.git(alone, "add", "-A")
        self.git(alone, "commit", "-q", "-m", "chore: start")
        self.assertQuiet(self.start(folder=alone))
        # A repository with a remote and no commit yet.
        empty = self.tmp / "empty"
        empty.mkdir()
        self.git(empty, "init", "-q", "-b", "main")
        self.git(empty, "remote", "add", "origin", str(self.tmp / "nowhere.git"))
        self.assertQuiet(self.start(folder=empty))

    def test_a_repository_that_is_not_a_harness_one_is_left_alone(self):
        origin = self.tmp / "plain-origin.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(origin))
        seed = self.tmp / "plain-seed"
        self.git(self.tmp, "clone", "-q", str(origin), str(seed))
        self.write_tree(seed, {"README.md": "a project\n"})
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "-q", "-m", "chore: start")
        self.git(seed, "push", "-q", "origin", "HEAD:main")
        repo = self.tmp / "plain-checkout"
        self.git(self.tmp, "clone", "-q", str(origin), str(repo))
        self.write_tree(seed, {"README.md": "a project, changed\n"})
        self.git(seed, "commit", "-q", "-am", "chore: change")
        self.git(seed, "push", "-q", "origin", "HEAD:main")
        before, fetched = self.head(repo), self.git(repo, "rev-parse", "origin/main").stdout.strip()
        self.assertQuiet(self.start(folder=repo))
        self.assertEqual(self.head(repo), before)
        self.assertEqual(self.git(repo, "rev-parse", "origin/main").stdout.strip(), fetched)

        # The core itself has no lock: its own files mark it, and it is kept fresh.
        self.write_tree(seed, {"bin/harness": ("#!/bin/sh\n", True), "profile.schema.yaml": "variables:\n"})
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "-q", "-m", "feat: the tool")
        self.git(seed, "push", "-q", "origin", "HEAD:main")
        self.git(repo, "pull", "-q", "origin", "main")
        self.write_tree(seed, {"README.md": "a project, changed again\n"})
        self.git(seed, "commit", "-q", "-am", "chore: change again")
        self.git(seed, "push", "-q", "origin", "HEAD:main")
        proc = self.start(folder=repo)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout,
                         "harness: plain-checkout fast-forwarded 1 commits to origin/main (harness none)\n")
        self.assertEqual(self.head(repo), self.git(origin, "rev-parse", "main").stdout.strip())

    def test_a_checkout_that_gains_its_lock_on_the_remote_is_a_harness_one(self):
        # No lock in the checkout yet (the sync pull request merged after it was cloned).
        self.git(self.repo, "rm", "-q", "--cached", ".claude/harness.lock")
        (self.repo / ".claude" / "harness.lock").unlink()
        self.git(self.repo, "commit", "-q", "-m", "chore: no lock here")
        self.git(self.repo, "checkout", "-q", "-b", "feat/parked")
        line = self.one_line(self.start())
        self.assertIn("harness none, origin/main has v0.5.0", line)

    def test_it_exits_0_whatever_breaks_and_writes_nothing_beside_itself(self):
        hooks = self.tmp / "config" / "harness" / "hooks"
        hooks.mkdir(parents=True)
        installed = hooks / "checkout-fresh"
        shutil.copy2(self.HOOK, installed)  # alone: it needs no file beside it
        self.publish("v0.6.0")
        event = json.dumps({"hook_event_name": "SessionStart", "cwd": str(self.repo)})
        proc = subprocess.run([str(installed)], input=event, text=True, capture_output=True, cwd=str(self.tmp),
                              env=self.env)
        self.assertIn("fast-forwarded 1 commits", self.one_line(proc))
        self.assertEqual(sorted(p.name for p in hooks.iterdir()), ["checkout-fresh"])
        # A lock that is not JSON, one that is not text, a profile that is not text: still one line or none.
        self.publish("v0.7.0")
        (self.repo / "scratch").mkdir()
        for name, data in ((".claude/harness.lock", b"not json\n"), (".claude/harness.lock", b"\xff\xfe not text"),
                           (".claude/harness/profile.yaml", b"\xff\xfe not text")):
            with self.subTest(file=name, data=data):
                (self.repo / name).write_bytes(data)
                proc = self.start()
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(proc.stderr, "")
                self.assertLessEqual(len(proc.stdout.splitlines()), 1, proc.stdout)
        # An error nothing in the hook expects (an event nested past the interpreter's depth): it
        # fails open, with no traceback.
        deep = self.start(payload="[" * 200000)
        self.assertEqual(deep.returncode, 0, deep.stderr[-300:])
        self.assertEqual(deep.stderr, "")
        self.assertLessEqual(len(deep.stdout.splitlines()), 1, deep.stdout)
        # No git on PATH at all.
        no_git = dict(self.env, PATH=str(self.bin_dir))
        proc = subprocess.run([sys.executable, str(self.HOOK)], input=event, text=True, capture_output=True,
                              cwd=str(self.repo), env=no_git)
        self.assertQuiet(proc)

    def test_it_is_wired_under_session_start_and_ships_executable(self):
        core = json.loads((REPO_ROOT / "settings" / "hooks-core.json").read_text())
        self.assertEqual(core["SessionStart"], [{
            "matcher": "startup|resume",
            "hooks": [{"type": "command", "command": '"$CLAUDE_PROJECT_DIR"/.claude/harness/hooks/checkout-fresh',
                       "timeout": 30}],
        }])
        listed = subprocess.run(["git", "ls-files", "-s", "hooks/checkout-fresh"], cwd=REPO_ROOT, capture_output=True,
                                text=True, check=True).stdout.split()
        self.assertEqual(listed[:1], ["100755"])
        self.assertEqual(subprocess.run(["git", "ls-files", "hooks/harness-age"], cwd=REPO_ROOT, capture_output=True,
                                        text=True, check=True).stdout, "")
        # The core names no host: the hook's fetch is capped at 5 s (door 3).
        source = self.HOOK.read_text()
        self.assertIn("FETCH_SECONDS = 5\n", source)
        self.assertNotIn("checkout\", \"-", source)
        for forbidden in ("\"reset\"", "\"checkout\"", "\"switch\"", "\"pull\"", "\"rebase\"", "\"stash\"", "\"clean\""):
            self.assertNotIn(forbidden, source, forbidden)


if __name__ == "__main__":
    unittest.main()

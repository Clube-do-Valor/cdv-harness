import json
import random
import shutil
import subprocess
import sys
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


class HarnessAgeTest(HookCase):
    """SessionStart hook: one line when the checkout's harness is older than the default branch's (D8)."""

    def setUp(self):
        super().setUp()
        self.write_profile("repo_name: app\ndefault_branch: main\n")
        self.origin = self.tmp / "origin.git"
        self.git(self.tmp, "init", "-q", "--bare", str(self.origin))
        self.seed = self.tmp / "seed"
        self.seed.mkdir()
        self.git(self.seed, "init", "-q", "-b", "main")
        self.publish("v0.4.0")
        self.git(self.repo, "init", "-q", "-b", "main")
        self.git(self.repo, "remote", "add", "origin", str(self.origin))
        self.git(self.repo, "fetch", "-q", "origin")

    def lock(self, ref):
        return json.dumps({"schema": 1, "source": "https://example.com/acme/harness.git", "ref": ref}, indent=2) + "\n"

    def publish(self, ref):
        """The default branch of the remote now carries a lock at `ref`."""
        (self.seed / ".claude").mkdir(exist_ok=True)
        (self.seed / ".claude" / "harness.lock").write_text(self.lock(ref))
        self.git(self.seed, "add", "-A")
        self.git(self.seed, "commit", "-q", "-m", f"chore(harness): sync core {ref}")
        self.git(self.seed, "push", "-q", str(self.origin), "main")

    def checkout_at(self, ref, repo=None):
        (repo or self.repo).joinpath(".claude", "harness.lock").write_text(self.lock(ref))

    def start(self, payload=None):
        event = {"session_id": "s1", "hook_event_name": "SessionStart", "source": "startup", "cwd": str(self.repo)}
        return self.hook("harness-age", event if payload is None else payload)

    def assertQuiet(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_harness_age_warns_only_when_the_lock_is_older(self):
        # Older: one warning line naming both versions.
        self.checkout_at("v0.3.0")
        older = self.start()
        self.assertEqual(older.returncode, 0, older.stdout + older.stderr)
        lines = [line for line in older.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, older.stdout)
        self.assertIn("v0.3.0", lines[0])
        self.assertIn("v0.4.0", lines[0])
        self.assertIn("origin/main", lines[0])
        self.assertEqual(older.stderr, "")
        # Equal: nothing. Newer than the remote: nothing.
        self.checkout_at("v0.4.0")
        self.assertQuiet(self.start())
        self.checkout_at("v0.10.0")
        self.assertQuiet(self.start())

        # No remote: nothing.
        bare = self.tmp / "no-remote"
        hooks = bare / ".claude" / "harness" / "hooks"
        shutil.copytree(self.hooks_dir, hooks)
        (bare / ".claude" / "harness" / "profile.yaml").write_text("repo_name: app\ndefault_branch: main\n")
        self.git(bare, "init", "-q", "-b", "main")
        self.checkout_at("v0.3.0", repo=bare)
        alone = subprocess.run([str(hooks / "harness-age")], input="{}", text=True, capture_output=True,
                               cwd=str(bare), env=self.env)
        self.assertQuiet(alone)

        # The hook reads the remote branch as last fetched and never fetches itself.
        self.checkout_at("v0.4.0")
        self.publish("v0.5.0")
        self.assertQuiet(self.start())
        self.git(self.repo, "fetch", "-q", "origin")
        self.assertIn("v0.5.0", self.start().stdout)

        # With no default_branch in the profile, the remote's HEAD names the branch.
        self.write_profile("repo_name: app\n")
        self.git(self.repo, "remote", "set-head", "origin", "main")
        self.assertIn("v0.5.0", self.start().stdout)

        # Exit 0 on anything else: input that is not JSON, no lock, a lock that is not JSON, no profile.
        self.assertEqual(self.start(payload="this is not json {").returncode, 0)
        self.checkout_at("v0.5.0")
        self.assertQuiet(self.start(payload="this is not json {"))
        (self.repo / ".claude" / "harness.lock").write_text("not json\n")
        self.assertQuiet(self.start())
        (self.repo / ".claude" / "harness.lock").write_bytes(b"\xff\xfe not text")
        self.assertQuiet(self.start())
        self.assertEqual(self.start().stderr, "")
        (self.repo / ".claude" / "harness.lock").unlink()
        self.assertQuiet(self.start())
        (self.repo / ".claude" / "harness" / "profile.yaml").unlink()
        self.checkout_at("v0.3.0")
        self.assertEqual(self.start().returncode, 0)
        self.assertEqual(sorted(p.name for p in self.hooks_dir.iterdir() if p.is_dir()), [])

        # Wired as a SessionStart hook of the core, through the project directory like the others.
        core = json.loads((REPO_ROOT / "settings" / "hooks-core.json").read_text())
        commands = [h["command"] for e in core["SessionStart"] for h in e["hooks"]]
        self.assertEqual(commands, ['"$CLAUDE_PROJECT_DIR"/.claude/harness/hooks/harness-age'])
        listed = subprocess.run(["git", "ls-files", "-s", "hooks/harness-age"], cwd=REPO_ROOT, capture_output=True,
                                text=True, check=True).stdout.split()
        self.assertEqual(listed[:1], ["100755"])


if __name__ == "__main__":
    unittest.main()

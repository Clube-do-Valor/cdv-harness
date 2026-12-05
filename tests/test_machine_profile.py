"""The machine settings file and the doctor (plan S1, criteria 1 to 7, Landing door 1).

`~/.config/cdv-harness/machine.yaml` ($XDG_CONFIG_HOME/cdv-harness/machine.yaml when that is set)
is read by every profile reader between the repository's profile.yaml and its profile.local.yaml.
Every test points XDG_CONFIG_HOME (and HOME) at a folder of its own: the machine's real file is
never read or written."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

from helpers import REPO_ROOT, HarnessTestCase, load_tool

SCRIPTS = REPO_ROOT / "skills" / "cdv-kickoff" / "scripts"
ROLE_TARGET = SCRIPTS / "role_target.py"
HOST_KEYS = ["delegate_tool", "restart_tool", "wait_tool", "worktree_tool", "launch_tool"]
ALL_HOST_KEYS = "".join(f"{key}: host-{key}\n" for key in HOST_KEYS)
ROLE_LINES = "role_builder: work sonnet high\naccount_work: provider-work\nmodel_sonnet: sonnet-id\n"
USER_HOOK_PREFIX ='"${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/harness/hooks/'
USER_HOOKS = ("card-check", "checkout-fresh")


def load_source(name, path):
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


class MachineCase(HarnessTestCase):
    def setUp(self):
        super().setUp()
        self.config = self.tmp / "config"
        self.env["XDG_CONFIG_HOME"] = str(self.config)
        self.repo = self.tmp / "repo"
        (self.repo / ".claude" / "harness" / "hooks").mkdir(parents=True)
        self.profile("repo_name: app\ndefault_branch: main\nrestart_tool: none\n")
        patcher = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.config), "HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def profile(self, text):
        """The repository profile, with the role line role_target.py resolves."""
        (self.repo / ".claude" / "harness" / "profile.yaml").write_text(text + ROLE_LINES)

    def local(self, text):
        (self.repo / ".claude" / "harness" / "profile.local.yaml").write_text(text)

    def machine(self, text, config=None):
        path = (config or self.config) / "cdv-harness" / "machine.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    # -- the readers, each loaded from its own file ---------------------------------------------

    def readers(self):
        """name -> a function of no argument returning the profile that reader sees for self.repo."""
        common = load_source("machine_run_common", SCRIPTS / "run_common.py")
        prod_read = load_source("machine_prod_read", REPO_ROOT / "bin" / "prod-read")
        hook_copy = self.repo / ".claude" / "harness" / "hooks" / "harness_hook.py"
        shutil.copyfile(REPO_ROOT / "hooks" / "harness_hook.py", hook_copy)
        hook = load_source("machine_harness_hook", hook_copy)
        tool = load_tool()
        return {
            "run_common.repo_profile": lambda: common.repo_profile(self.repo),
            "harness_hook.load_profile": hook.load_profile,
            "prod-read load_profile": lambda: prod_read.load_profile(self.repo),
            "harness load_profile": lambda: tool.load_profile(self.repo),
            "role_target.py": self.role_target,
        }

    def role_target(self):
        """role_target.py, run as a session runs it; its JSON carries `delegate_tool` (the host key
        it prints) and the model."""
        proc = subprocess.run([sys.executable, str(ROLE_TARGET), "builder", "--root", str(self.repo)],
                              capture_output=True, text=True, env=dict(os.environ))
        sys.stderr.write(proc.stderr)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def seen(self, key="restart_tool"):
        """reader name -> (the value it reads for key, what it printed on stderr)."""
        out = {}
        for name, read in self.readers().items():
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                values = read()
            value = values.get("delegate_tool" if name == "role_target.py" else key)
            out[name] = (value if value not in (None, "") else "none", err.getvalue())
        return out


class MachineFileTest(MachineCase):
    # Criterion 1 ----------------------------------------------------------------------------

    def test_machine_file_only_gives_the_key_to_every_reader(self):
        self.profile("repo_name: app\ndefault_branch: main\nrestart_tool: none\ndelegate_tool: none\n")
        self.machine("restart_tool: host-restart\ndelegate_tool: host-restart\n")
        for name, (value, err) in self.seen().items():
            with self.subTest(reader=name):
                self.assertEqual(value, "host-restart")
                self.assertEqual(err, "")

    def test_local_profile_wins_over_the_machine_file(self):
        self.machine("restart_tool: host-restart\ndelegate_tool: host-restart\n")
        self.local("restart_tool: own-restart\ndelegate_tool: own-restart\n")
        for name, (value, _err) in self.seen().items():
            with self.subTest(reader=name):
                self.assertEqual(value, "own-restart")

    def test_neither_file_leaves_the_key_none(self):
        for name, (value, err) in self.seen().items():
            with self.subTest(reader=name):
                self.assertEqual(value, "none")
                self.assertEqual(err, "")

    def test_machine_file_wins_over_the_repository_profile_key_by_key(self):
        self.profile("repo_name: app\ndefault_branch: main\nrestart_tool: repo-restart\nwait_tool: repo-wait\n")
        self.machine("restart_tool: host-restart\nconfig_dirs:\n  - ~/.claude\n  - ~/.claude-second\n")
        common = load_source("machine_run_common", SCRIPTS / "run_common.py")
        values = common.repo_profile(self.repo)
        self.assertEqual(values["restart_tool"], "host-restart")
        self.assertEqual(values["wait_tool"], "repo-wait")
        self.assertEqual(values["repo_name"], "app")
        self.assertEqual(values["config_dirs"], ["~/.claude", "~/.claude-second"])

    def test_role_target_reads_the_model_ids_from_the_machine_file(self):
        self.machine("account_work: provider-work\nmodel_sonnet: sonnet-from-machine\ndelegate_tool: host-delegate\n")
        proc = subprocess.run([sys.executable, str(ROLE_TARGET), "builder", "--root", str(self.repo)],
                              capture_output=True, text=True, env=dict(os.environ))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        target = json.loads(proc.stdout)
        self.assertEqual((target["provider"], target["model"], target["delegate_tool"]),
                         ("provider-work", "sonnet-from-machine", "host-delegate"))

    # Criterion 2 ----------------------------------------------------------------------------

    def test_xdg_config_home_moves_the_file_and_home_config_is_the_default(self):
        home_file = self.home / ".config"
        self.machine("restart_tool: from-home\ndelegate_tool: from-home\n", config=home_file)
        self.machine("restart_tool: from-xdg\ndelegate_tool: from-xdg\n")
        for name, (value, _err) in self.seen().items():
            with self.subTest(reader=name, xdg="set"):
                self.assertEqual(value, "from-xdg")
        for unset in ({}, {"XDG_CONFIG_HOME": "relative/config"}):
            with mock.patch.dict(os.environ, unset):
                if not unset:
                    os.environ.pop("XDG_CONFIG_HOME")
                for name, (value, _err) in self.seen().items():
                    with self.subTest(reader=name, xdg=unset.get("XDG_CONFIG_HOME", "unset")):
                        self.assertEqual(value, "from-home")

    # Criterion 6 ----------------------------------------------------------------------------

    def test_a_file_that_is_not_flat_yaml_is_named_once_and_left_out(self):
        self.local("wait_tool: own-wait\n")
        bad = {
            "nested mapping": ("restart_tool: host-restart\nhost:\n  name: x\n", 3),
            "flow list": ("restart_tool: host-restart\nconfig_dirs: [a, b]\n", 2),
            "tab": ("restart_tool: host-restart\n\tdelegate_tool: x\n", 2),
            "item without key": ("- ~/.claude\nrestart_tool: host-restart\n", 1),
            "key twice": ("restart_tool: host-restart\nrestart_tool: other\n", 2),
            "document marker": ("---\nrestart_tool: host-restart\n", 1),
            "block scalar": ("restart_tool: |\n", 1),
        }
        for kind, (text, line) in bad.items():
            path = self.machine(text)
            for name, (value, err) in self.seen().items():
                with self.subTest(kind=kind, reader=name):
                    self.assertEqual(value, "none")
                    lines = [x for x in err.splitlines() if x.strip()]
                    self.assertEqual(len(lines), 1, err)
                    self.assertIn(f"{path}:{line}:", lines[0])
                    self.assertIn("repository profile alone", lines[0])
            # The rest of the profile still holds: the repository's and the local file's keys.
            common = load_source("machine_run_common", SCRIPTS / "run_common.py")
            with contextlib.redirect_stderr(io.StringIO()):
                values = common.repo_profile(self.repo)
            self.assertEqual((values["repo_name"], values["wait_tool"]), ("app", "own-wait"))

    def test_a_flat_file_with_comments_and_lists_prints_nothing(self):
        self.machine("# this machine\nrestart_tool: host-restart  # the host call\ndelegate_tool: host-restart\n"
                     "config_dirs:\n  - ~/.claude\n- ~/.claude-second\n\nwait_tool: 'quoted: value'\n")
        for name, (value, err) in self.seen().items():
            with self.subTest(reader=name):
                self.assertEqual((value, err), ("host-restart", ""))

    def test_sync_reads_the_machine_file_and_goes_on_without_a_bad_one(self):
        core = self.make_core()
        repo = self.make_consumer()
        self.machine("restart_tool: host-restart\nlaunch_tool: host-launch\nconfig_dirs:\n  - ~/.claude\n")
        result = self.sync(repo, core, "v0.1.0", check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("unknown key", result.stderr)
        path = self.machine("restart_tool: [a]\n")
        result = self.harness("sync", "v0.1.0", "--from", str(core), "--repo", str(repo))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"{path}:1:", result.stderr)


class SyncRefusesMachineFileTest(HarnessTestCase):
    # Criterion 7 ----------------------------------------------------------------------------

    def test_sync_refuses_a_core_file_named_machine_yaml_and_changes_nothing(self):
        core = self.make_core(extra={"skills/cdv-debug/references/machine.yaml": "restart_tool: x\n"})
        repo = self.make_consumer()
        result = self.sync(repo, core, "v0.1.0", check=False)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("machine.yaml", result.stderr)
        self.assertEqual(self.status(repo), "")
        self.assertFalse((repo / ".claude" / "harness.lock").exists())
        self.assertFalse((repo / ".claude" / "skills").exists())

    def test_sync_vendors_a_core_without_one(self):
        core = self.make_core(extra={"skills/cdv-debug/references/machine-notes.yaml": "a: b\n"})
        repo = self.make_consumer()
        result = self.sync(repo, core, "v0.1.0", check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((repo / ".claude/skills/cdv-debug/references/machine-notes.yaml").is_file())

    def test_sync_user_refuses_it_too(self):
        extra = {
            "skills/cdv-notion/SKILL.md": "---\nname: cdv-notion\n---\n",
            "skills/cdv-notion-ticket/SKILL.md": "---\nname: cdv-notion-ticket\n---\n",
            "skills/cdv-notion-project/SKILL.md": "---\nname: cdv-notion-project\n---\n",
        }
        good = self.make_core(name="good", extra=extra)
        result = self.harness("sync", "--user", "v0.1.0", "--from", str(good))
        self.assertEqual(result.returncode, 0, result.stderr)
        bad = self.make_core(name="bad", extra={**extra, "skills/cdv-grilling/machine.yaml": "restart_tool: x\n"})
        config = self.tmp / "other-config"
        result = self.harness("sync", "--user", "v0.1.0", "--from", str(bad), "--config-dir", str(config))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("machine.yaml", result.stderr)
        self.assertFalse(config.exists())


class DoctorTest(MachineCase):
    def doctor(self, *extra):
        return self.harness("doctor", *extra)

    def lines(self, result):
        return [line for line in result.stdout.splitlines() if line.strip()]

    def install_hook(self, config, wired=True, file=True, names=USER_HOOKS):
        """The user hooks `names` in a config dir: their files, and the calls to them in settings.json."""
        hooks = {}
        for name in names:
            if file:
                hook = config / "harness" / "hooks" / name
                hook.parent.mkdir(parents=True, exist_ok=True)
                hook.write_text("#!/bin/sh\n")
            if wired:
                event = "SessionStart" if name == "checkout-fresh" else "PostToolUse"
                hooks[event] = [{"matcher": ".*", "hooks": [{"type": "command", "command": USER_HOOK_PREFIX + name}]}]
        config.mkdir(parents=True, exist_ok=True)
        (config / "settings.json").write_text(json.dumps({"hooks": hooks}))

    # Criterion 3 ----------------------------------------------------------------------------

    def test_names_each_host_key_left_none_and_exits_1(self):
        result = self.doctor()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        named = [key for key in HOST_KEYS if any(f"host key {key} is none" in line for line in self.lines(result))]
        self.assertEqual(named, HOST_KEYS)
        self.machine("delegate_tool: host-delegate\nrestart_tool: none\nwait_tool: host-wait\n"
                     "worktree_tool: host-worktree\nlaunch_tool: host-launch\n")
        result = self.doctor()
        self.assertEqual(result.returncode, 1)
        host_lines = [line for line in self.lines(result) if line.startswith("host key")]
        self.assertEqual(len(host_lines), 1, result.stdout)
        self.assertIn("restart_tool", host_lines[0])
        self.assertIn(str(self.config / "cdv-harness" / "machine.yaml"), host_lines[0])

    def test_exits_0_when_nothing_is_missing(self):
        self.machine(ALL_HOST_KEYS)
        result = self.doctor()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("host key", result.stdout)
        self.assertIn("nothing to fix", result.stdout)

    def test_a_bad_machine_file_is_named_and_every_key_counts_as_unset(self):
        path = self.machine(ALL_HOST_KEYS + "oops\n")
        result = self.doctor()
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"{path}:6:", result.stderr)
        self.assertEqual(len([line for line in self.lines(result) if line.startswith("host key")]), 5)

    # Criterion 4 ----------------------------------------------------------------------------

    def consumer_with_lock(self, name, ref):
        repo = self.make_consumer(name=name)
        (repo / ".claude" / "harness.lock").write_text(json.dumps({"schema": 1, "ref": ref}))
        self.commit_all(repo, "chore: lock")
        self.git(repo, "push", "-q", "origin", "main")
        return repo

    def advance_remote(self, repo, ref):
        """One commit on the remote's main that the checkout has fetched but not merged."""
        other = self.tmp / f"{repo.name}-other"
        self.git(self.tmp, "clone", "-q", str(self.tmp / f"{repo.name}-remote.git"), str(other))
        (other / ".claude" / "harness.lock").write_text(json.dumps({"schema": 1, "ref": ref}))
        self.commit_all(other, "chore: newer lock")
        self.git(other, "push", "-q", "origin", "main")
        self.git(repo, "fetch", "-q", "origin")

    def consumers(self, *repos):
        path = self.config / "cdv-harness" / "consumers.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("consumers:\n" + "".join(f"  - {repo}\n" for repo in repos))

    def test_names_a_checkout_behind_or_detached_with_its_harness_ref(self):
        self.machine(ALL_HOST_KEYS)
        current = self.consumer_with_lock("current", "v0.1.0")
        behind = self.consumer_with_lock("behind", "v0.1.0")
        self.advance_remote(behind, "v0.2.0")
        detached = self.consumer_with_lock("detached", "v0.1.0")
        self.git(detached, "checkout", "-q", "--detach", "HEAD")
        self.consumers(current, behind, detached)
        result = self.doctor()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        checkout_lines = [line for line in self.lines(result) if line.startswith("checkout ")]
        self.assertEqual(len(checkout_lines), 2, result.stdout)
        behind_line = next(line for line in checkout_lines if str(behind) in line)
        self.assertIn("main, 1 commits behind origin/main", behind_line)
        self.assertIn("harness v0.1.0 (origin/main has v0.2.0)", behind_line)
        detached_line = next(line for line in checkout_lines if str(detached) in line)
        self.assertIn("detached at", detached_line)
        self.assertIn("0 commits behind origin/main", detached_line)
        self.assertIn("harness v0.1.0", detached_line)
        self.assertFalse(any(str(current) + ":" in line for line in checkout_lines))

    def test_current_checkouts_exit_0_and_the_consumers_file_can_be_given(self):
        self.machine(ALL_HOST_KEYS)
        current = self.consumer_with_lock("current", "v0.1.0")
        listing = self.tmp / "listing.yaml"
        listing.write_text(f"consumers:\n  - {current}\n")
        result = self.doctor("--consumers", str(listing))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        missing = self.tmp / "missing"
        listing.write_text(f"consumers:\n  - {missing}\n")
        result = self.doctor("--consumers", str(listing))
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"checkout {missing}", result.stdout)

    def test_a_broken_checkout_is_one_line_and_the_next_ones_are_still_checked(self):
        self.machine(ALL_HOST_KEYS + f"config_dirs:\n  - {self.tmp / 'claude-empty'}\n")
        # A checkout whose HEAD names a branch with no commit: git cannot count from it.
        unborn = self.consumer_with_lock("unborn", "v0.1.0")
        self.git(unborn, "checkout", "-q", "--orphan", "nothing-yet")
        behind = self.consumer_with_lock("behind", "v0.1.0")
        self.advance_remote(behind, "v0.2.0")
        self.consumers(unborn, behind)
        result = self.doctor()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        lines = self.lines(result)
        broken = [line for line in lines if line.startswith(f"checkout {unborn}: ")]
        self.assertEqual(len(broken), 1, result.stdout + result.stderr)
        self.assertNotIn("\n", broken[0])
        # The checkouts listed after it and the config dirs are still checked.
        self.assertTrue([line for line in lines if str(behind) in line and "1 commits behind origin/main" in line], result.stdout)
        self.assertTrue([line for line in lines if line.startswith("config dir ") and "claude-empty" in line], result.stdout)

    # Criterion 5 ----------------------------------------------------------------------------

    def test_names_a_config_dir_that_lacks_a_user_hook(self):
        first, second, third = self.tmp / "claude-a", self.tmp / "claude-b", self.tmp / "claude-c"
        self.install_hook(first)
        self.install_hook(second, wired=False)
        third.mkdir()
        fourth = self.tmp / "claude-d"
        self.install_hook(fourth, file=False)
        self.machine(ALL_HOST_KEYS + f"config_dirs:\n  - {first}\n  - {second}\n  - {third}\n  - {fourth}\n")
        result = self.doctor()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        named = [line for line in self.lines(result) if line.startswith("config dir")]
        self.assertEqual(len(named), 6, result.stdout)
        # Settings that do not call the hook, a dir with nothing, and a call whose file is missing:
        # one line per user hook of the core, `checkout-fresh` (door 3) among them.
        for lacking in (second, third, fourth):
            for hook in USER_HOOKS:
                self.assertTrue(any(str(lacking) + " " in line and f"user hook {hook}:" in line for line in named),
                                (lacking, hook))
        self.assertFalse(any(str(first) + " " in line for line in named))
        self.install_hook(second)
        self.install_hook(third)
        self.install_hook(fourth)
        result = self.doctor()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # A config dir synced before `checkout-fresh` existed holds `card-check` alone: it is named.
        self.install_hook(fourth, names=("card-check",))
        (fourth / "harness" / "hooks" / "checkout-fresh").unlink()
        result = self.doctor()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        named = [line for line in self.lines(result) if line.startswith("config dir")]
        self.assertEqual(len(named), 1, result.stdout)
        self.assertIn(f"config dir {fourth} lacks the user hook checkout-fresh:", named[0])
        self.assertEqual(load_tool().USER_HOOKS, list(USER_HOOKS))


if __name__ == "__main__":
    import unittest

    unittest.main()

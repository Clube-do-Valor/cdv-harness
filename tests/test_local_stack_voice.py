"""The local stack and the voice guide (plan S8, criteria 38 to 40).

38 and 39 are text: the house block (`instructions/house.md`, written as it is into a consumer's
instructions file) and the kickoff's `slack-draft` recipe each hold one sentence for a profile that
sets the key and one for a profile that does not. 40 is a guard: `voice_guide` is private, so
`run_profile.py validate` and `harness sync` refuse it in a repository's committed profile.yaml and
accept it from the machine file and from profile.local.yaml."""

import os
import re
import unittest

from helpers import REPO_ROOT, HarnessTestCase, load_tool
from test_kickoff_profile import VALID_RUN, script, sentences

HOUSE = REPO_ROOT / "instructions" / "house.md"
RECIPE = REPO_ROOT / "skills" / "cdv-kickoff" / "references" / "optional" / "slack-draft.md"


def holding(path, *patterns):
    """The sentences of a file that hold every pattern."""
    regexes = [re.compile(p, re.I) for p in patterns]
    return [s for s in sentences(path.read_text(encoding="utf-8")) if all(r.search(s) for r in regexes)]


class HouseBlockLocalStackTest(unittest.TestCase):
    # Criterion 38 ---------------------------------------------------------------------------

    def test_with_the_key_set_a_failed_probe_starts_the_stack_and_runs_again(self):
        found = holding(HOUSE, r"`profile\.cmd_local_stack` is set", r"container or the database is down",
                        r"run that command", r"run the probe again", r"never report that you could not check")
        self.assertEqual(len(found), 1, "one sentence of the house block holds the whole rule")

    def test_without_the_key_the_session_says_what_is_down(self):
        found = holding(HOUSE, r"`profile\.cmd_local_stack` missing or `none`", r"say which service is down")
        self.assertEqual(len(found), 1)
        # The branch with no command never tells the session to run one.
        self.assertNotRegex(found[0], r"run the probe again|run that command")

    def test_the_schema_declares_the_key_as_an_optional_command(self):
        schema = load_tool().parse_schema_text((REPO_ROOT / "profile.schema.yaml").read_text())
        entry = schema["variables"]["cmd_local_stack"]
        self.assertEqual((entry["type"], entry["required"]), ("string", False))
        self.assertRegex(entry["description"], r"default `none`")


class VoiceGuideTextTest(unittest.TestCase):
    # Criterion 39 ---------------------------------------------------------------------------

    def test_house_block_reads_the_guide_before_any_slack_draft(self):
        found = holding(HOUSE, r"`profile\.voice_guide` is set", r"read that file before writing any Slack draft",
                        r"never in the repository")
        self.assertEqual(len(found), 1)
        self.assertRegex(found[0], r"in a run or in a free thread")

    def test_house_block_without_the_guide_takes_the_voice_from_the_messages(self):
        found = holding(HOUSE, r"`profile\.voice_guide` missing or `none`", r"developer's own last messages")
        self.assertEqual(len(found), 1)

    def test_recipe_reads_the_guide_before_the_draft_is_written(self):
        text = RECIPE.read_text(encoding="utf-8")
        found = holding(RECIPE, r"`profile\.voice_guide` is set", r"read that file whole before writing the draft")
        self.assertEqual(len(found), 1)
        # The step that reads the guide comes before the step that writes the reply.
        self.assertLess(text.index("profile.voice_guide"), text.index("Write the reply"))
        self.assertTrue(holding(RECIPE, r"`profile\.voice_guide` missing or `none`", r"three messages are the only guide"))

    def test_neither_text_names_a_host_tool(self):
        for path in (HOUSE, RECIPE):
            with self.subTest(file=path.name):
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"mcp__")

    def test_the_schema_declares_the_key_as_a_machine_key(self):
        schema = load_tool().parse_schema_text((REPO_ROOT / "profile.schema.yaml").read_text())
        entry = schema["variables"]["voice_guide"]
        self.assertEqual((entry["type"], entry["required"]), ("string", False))
        self.assertRegex(entry["description"], r"machine settings file")
        self.assertRegex(entry["description"], r"refuse it in a repository's profile\.yaml")


class VoiceGuideIsPrivateTest(HarnessTestCase):
    # Criterion 40 ---------------------------------------------------------------------------

    def setUp(self):
        super().setUp()
        self.config = self.tmp / "config"
        self.env["XDG_CONFIG_HOME"] = str(self.config)
        self.core = self.make_core()

    def machine(self, text):
        path = self.config / "cdv-harness" / "machine.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run_file(self, repo):
        path = repo / ".specs" / "features" / "invoice-export" / "run.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(VALID_RUN)
        return path

    def validate(self, repo, cwd=None):
        env = dict(os.environ, XDG_CONFIG_HOME=str(self.config), XDG_STATE_HOME=str(self.tmp / "state"))
        return script("run_profile.py", "validate", self.run_file(repo), cwd=cwd or self.tmp, env=env)

    def test_sync_refuses_the_key_in_the_repository_profile_and_changes_nothing(self):
        repo = self.make_consumer(voice_guide="~/.config/cdv-harness/voice.md")
        result = self.sync(repo, self.core, "v0.1.0", check=False)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertRegex(result.stderr, r"profile\.yaml:\d+: voice_guide: private")
        self.assertIn("nothing was changed", result.stderr)
        self.assertEqual(self.status(repo), "")
        self.assertFalse((repo / ".claude" / "harness.lock").exists())
        self.assertFalse((repo / ".claude" / "skills").exists())

    def test_run_profile_validate_refuses_the_key_in_the_repository_profile(self):
        repo = self.make_consumer(voice_guide="~/.config/cdv-harness/voice.md")
        result = self.validate(repo)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        profile = repo / ".claude" / "harness" / "profile.yaml"
        number = profile.read_text().splitlines().index("voice_guide: ~/.config/cdv-harness/voice.md") + 1
        self.assertIn(f"{profile}:{number}: voice_guide: private", result.stdout)
        self.assertNotIn("is valid", result.stdout)

    def test_run_profile_validate_finds_the_repository_it_runs_in(self):
        # A run profile kept outside the repository (a work folder elsewhere): the repository is the
        # one the command runs in.
        repo = self.make_consumer(voice_guide="~/voice.md")
        outside = self.tmp / "work" / "run.yaml"
        outside.parent.mkdir()
        outside.write_text(VALID_RUN)
        env = dict(os.environ, XDG_CONFIG_HOME=str(self.config))
        (repo / "docs").mkdir()
        result = script("run_profile.py", "validate", outside, cwd=repo / "docs", env=env)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("voice_guide: private", result.stdout)
        # From a folder of no repository the same file is valid.
        result = script("run_profile.py", "validate", outside, cwd=self.tmp, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_both_accept_the_key_from_the_machine_file(self):
        repo = self.make_consumer()
        self.machine("voice_guide: ~/.config/cdv-harness/voice.md\n")
        result = self.validate(repo)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.sync(repo, self.core, "v0.1.0", check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("unknown key", result.stderr)
        self.assertEqual(load_source_profile(repo, self.config)["voice_guide"], "~/.config/cdv-harness/voice.md")

    def test_both_accept_the_key_from_the_local_profile(self):
        repo = self.make_consumer()
        (repo / ".claude" / "harness" / "profile.local.yaml").write_text("voice_guide: /somewhere/voice.md\n")
        result = self.validate(repo)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.sync(repo, self.core, "v0.1.0", check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("unknown key", result.stderr)

    def test_none_in_the_repository_profile_is_not_a_guide(self):
        repo = self.make_consumer(voice_guide="none")
        self.assertEqual(self.validate(repo).returncode, 0)
        result = self.sync(repo, self.core, "v0.1.0", check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def load_source_profile(repo, config):
    """The merged profile as the kickoff's scripts read it, with the machine file of `config`."""
    from unittest import mock  # noqa: PLC0415

    from test_machine_profile import SCRIPTS, load_source  # noqa: PLC0415

    with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config)}):
        return load_source("voice_run_common", SCRIPTS / "run_common.py").repo_profile(repo)


if __name__ == "__main__":
    unittest.main()

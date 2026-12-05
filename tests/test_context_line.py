import json
import os
import shutil
import subprocess
import unittest

from helpers import REPO_ROOT, HarnessTestCase

ORDERS = ".specs/features/billing/standing-orders.md"
CHILD_PROMPT = (
    "# Brief - role `builder` of `billing`\n\n"
    f"Standing orders: `{ORDERS}` - read them first; they bind you.\n"
    "Run profile: `.specs/features/billing/run.yaml` - read it next.\n"
    "Role: `builder`.\n\nBuild slice S2.\n"
)
ORCHESTRATOR_PROMPT = (
    "Continue the kickoff run `billing` in this worktree as its orchestrator. Read the standing orders "
    f"`{ORDERS}`, the run profile `.specs/features/billing/run.yaml` and the handoff file "
    "`.specs/features/billing/handoffs/orchestrator-02.md`, and go on with the stage `run_status.py show` names."
)
OWN_PROMPT = "Why does the invoice total round down? Look at the billing module and tell me."
RESTART_TOOL = "mcp__host__restart_thread"


def user(content, **extra):
    return {"type": "user", "isSidechain": False, "message": {"role": "user", "content": content}, **extra}


def assistant(tokens=None, usage=None, **extra):
    """An assistant entry whose request carried `tokens` of input, spread over the three counters."""
    if usage is None:
        usage = {"input_tokens": 7, "cache_read_input_tokens": tokens - 1007, "cache_creation_input_tokens": 1000,
                 "output_tokens": 950000}
    message = {"role": "assistant", "model": "model-1", "content": [{"type": "text", "text": "ok"}], "usage": usage}
    return {"type": "assistant", "isSidechain": False, "message": message, **extra}


def tool_result(text="done"):
    return user([{"type": "tool_result", "tool_use_id": "t1", "content": text}])


class ContextLineTest(HarnessTestCase):
    """PostToolUse hook `context-line` (door 4, criteria 20 to 22): a session of a run past the line is
    told to hand off. Every transcript, profile, machine file and state file is a temporary one."""

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        self.hooks_dir = self.repo / ".claude" / "harness" / "hooks"
        self.hooks_dir.mkdir(parents=True)
        for name in ("context-line", "harness_hook.py"):
            shutil.copy2(REPO_ROOT / "hooks" / name, self.hooks_dir / name)
        self.write_profile("repo_name: app\n")
        self.cache = self.tmp / "cache"
        self.config = self.tmp / "xdg-config"
        self.env.update({"XDG_CACHE_HOME": str(self.cache), "XDG_CONFIG_HOME": str(self.config)})
        self.transcript = self.tmp / "transcripts" / "s1.jsonl"
        self.transcript.parent.mkdir()

    def write_profile(self, text, name="profile.yaml"):
        (self.repo / ".claude" / "harness" / name).write_text(text)

    def write_machine(self, text):
        (self.config / "cdv-harness").mkdir(parents=True, exist_ok=True)
        (self.config / "cdv-harness" / "machine.yaml").write_text(text)

    def write(self, entries, path=None):
        lines = [entry if isinstance(entry, str) else json.dumps(entry) for entry in entries]
        (path or self.transcript).write_text("".join(line + "\n" for line in lines))

    def session(self, tokens, prompt=CHILD_PROMPT):
        """A transcript: the first prompt, then a request of `tokens` input that called a tool."""
        self.write([{"type": "summary", "summary": "x"}, user(prompt), assistant(tokens), tool_result()])

    def event(self, **changes):
        event = {"session_id": "s1", "transcript_path": str(self.transcript), "cwd": str(self.repo),
                 "hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "true"},
                 "tool_response": {"stdout": "", "stderr": ""}, "tool_use_id": "t1"}
        event.update(changes)
        return {key: value for key, value in event.items() if value is not None}

    def fire(self, payload=None, **changes):
        data = payload if isinstance(payload, str) else json.dumps(self.event(**changes))
        return subprocess.run([str(self.hooks_dir / "context-line")], input=data, text=True, capture_output=True,
                              cwd=str(self.repo), env=self.env)

    def assertSilent(self, proc):
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))

    def assertSays(self, proc, *needles):
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
        self.assertTrue(proc.stderr.startswith("context-line: "), proc.stderr)
        for needle in needles:
            self.assertIn(needle, proc.stderr)

    # -- criterion 20: the line -----------------------------------------------------------

    def test_one_token_under_the_line_says_nothing_and_the_line_itself_gives_the_message(self):
        self.session(299999)
        self.assertSilent(self.fire())
        self.session(300000)
        self.assertSays(self.fire(), "300,000 input tokens", "context line of 300,000")

    def test_the_size_is_input_plus_cache_read_plus_cache_write_and_never_the_output(self):
        # Each counter alone is under the line, and so is each pair: only the three together reach it.
        usage = {"input_tokens": 100000, "cache_read_input_tokens": 100000, "cache_creation_input_tokens": 100000,
                 "output_tokens": 0}
        self.write([user(CHILD_PROMPT), assistant(usage=usage)])
        self.assertSays(self.fire(), "300,000 input tokens")
        for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            with self.subTest(without=key):
                self.write([user(CHILD_PROMPT), assistant(usage={**usage, key: 99999})])
                self.assertSilent(self.fire(session_id=f"without-{key}"))
                self.write([user(CHILD_PROMPT), assistant(usage={k: v for k, v in usage.items() if k != key})])
                self.assertSilent(self.fire(session_id=f"missing-{key}"))
        # The output of a request is not its input.
        self.write([user(CHILD_PROMPT), assistant(usage={"input_tokens": 10, "output_tokens": 900000})])
        self.assertSilent(self.fire(session_id="output"))

    def test_a_session_whose_first_prompt_names_no_standing_orders_is_left_alone_at_900000(self):
        self.session(900000, prompt=OWN_PROMPT)
        self.assertSilent(self.fire())
        # Standing orders named later in the thread do not make it a run's session: the first prompt decides.
        self.write([user(OWN_PROMPT), assistant(1000), user(f"now read {ORDERS}"), assistant(900000)])
        self.assertSilent(self.fire())
        # A tool result or a note of the host that names the file is not a prompt.
        self.write([user(f"note: {ORDERS}", isMeta=True), tool_result(f"cat {ORDERS}"), user(OWN_PROMPT),
                    assistant(900000)])
        self.assertSilent(self.fire())
        self.assertFalse(self.cache.exists())

    def test_the_first_prompt_is_read_past_host_notes_and_as_text_blocks(self):
        blocks = [{"type": "text", "text": "<reminder>context</reminder>"}, {"type": "text", "text": CHILD_PROMPT}]
        # Lines that are not entries (not JSON, or JSON that is no object) are passed over, at both ends.
        self.write([{"type": "summary", "summary": "s"}, "not json at all", "3", '["a list"]', "null",
                    user("meta", isMeta=True), user(blocks), assistant(300000), user(OWN_PROMPT), tool_result(),
                    '["a list"]', "3", "null", "cut short {"])
        self.assertSays(self.fire(), "commit")

    def test_the_last_request_is_the_one_measured(self):
        # An earlier request past the line, the last one under it (a compacted session): nothing.
        self.write([user(CHILD_PROMPT), assistant(450000), tool_result(), assistant(120000), tool_result()])
        self.assertSilent(self.fire())
        # A subagent's request, and an entry the host wrote with no request behind it, are not the session's.
        self.write([user(CHILD_PROMPT), assistant(120000), assistant(450000, isSidechain=True),
                    assistant(usage={"input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}),
                    {"type": "assistant", "message": {"content": []}}, tool_result()])
        self.assertSilent(self.fire())
        self.write([user(CHILD_PROMPT), assistant(120000), assistant(310000), assistant(120000, isSidechain=True),
                    assistant(usage={"input_tokens": 0}), tool_result()])
        self.assertSays(self.fire(), "310,000 input tokens")
        # A usage that does not hold numbers is not a request.
        self.write([user(CHILD_PROMPT), assistant(310000), assistant(usage={"input_tokens": "900000"}), tool_result()])
        self.assertSays(self.fire(session_id="text-usage"), "310,000 input tokens")

    def test_the_last_request_is_found_behind_a_tool_result_larger_than_the_first_read(self):
        big = "x" * 700000
        self.write([user(CHILD_PROMPT), assistant(300000), tool_result(big), tool_result(big)])
        self.assertSays(self.fire(), "300,000 input tokens")
        self.write([user(CHILD_PROMPT), assistant(299999), tool_result(big), tool_result(big)])
        self.assertSilent(self.fire(session_id="s2"))

    def test_context_line_set_in_the_profile_moves_the_line(self):
        self.write_profile("repo_name: app\ncontext_line: 200000\n")
        self.session(199999)
        self.assertSilent(self.fire())
        self.session(200000)
        self.assertSays(self.fire(), "200,000 input tokens", "context line of 200,000")
        self.write_profile("repo_name: app\ncontext_line: 400000\n")
        self.session(399999)
        self.assertSilent(self.fire(session_id="higher"))
        self.session(400000)
        self.assertSays(self.fire(session_id="higher"), "context line of 400,000")

    def test_the_machine_file_and_the_local_profile_set_the_line_in_that_order(self):
        self.session(250000)
        self.write_machine("context_line: 250000\n")
        self.assertSays(self.fire(session_id="machine"), "context line of 250,000")
        self.write_profile("context_line: 260000\n", name="profile.local.yaml")
        self.assertSilent(self.fire(session_id="local"))
        self.session(260000)
        self.assertSays(self.fire(session_id="local"), "context line of 260,000")

    def test_a_line_that_is_not_a_positive_number_or_no_profile_at_all_is_the_default(self):
        for value in ("none", "0", "-5", "many", "3e5", "''"):
            with self.subTest(value=value):
                self.write_profile(f"repo_name: app\ncontext_line: {value}\n")
                self.session(299999)
                self.assertSilent(self.fire(session_id=f"v-{value}"))
                self.session(300000)
                self.assertSays(self.fire(session_id=f"v-{value}"), "context line of 300,000")
        (self.repo / ".claude" / "harness" / "profile.yaml").unlink()
        self.session(299999)
        self.assertSilent(self.fire(session_id="no-profile"))
        self.session(300000)
        self.assertSays(self.fire(session_id="no-profile"), "context line of 300,000")

    # -- criterion 20: who is told what ---------------------------------------------------

    def test_a_child_is_told_to_commit_write_its_handoff_file_and_stop(self):
        self.write_profile(f"repo_name: app\nrestart_tool: {RESTART_TOOL}\n")
        self.session(300000)
        proc = self.fire()
        self.assertSays(proc, "commit what is done", "write your handoff file `handoffs/<role>-NN.md`", "and stop")
        self.assertNotIn("restart", proc.stderr)
        self.assertNotIn(RESTART_TOOL, proc.stderr)

    def test_an_orchestrator_is_told_to_write_its_handoff_file_and_restart(self):
        self.write_profile(f"repo_name: app\nrestart_tool: {RESTART_TOOL}\n")
        self.session(300000, prompt=ORCHESTRATOR_PROMPT)
        proc = self.fire()
        self.assertSays(proc, "write `handoffs/orchestrator-NN.md`",
                        f"restart this thread with a fresh context through `profile.restart_tool` (`{RESTART_TOOL}`)",
                        "end the turn")
        self.assertNotIn("and stop.", proc.stderr)
        self.assertNotIn("commit what is done", proc.stderr)
        # With no restart tool it is told so, and never told to call one.
        self.write_profile("repo_name: app\nrestart_tool: none\n")
        proc = self.fire(session_id="no-tool")
        self.assertSays(proc, "write `handoffs/orchestrator-NN.md`", "`profile.restart_tool` is `none`",
                        "go on with the next stage")
        self.assertNotIn("restart this thread", proc.stderr)

    def test_the_role_line_of_a_brief_decides_before_a_handoff_file_it_names(self):
        resumed = CHILD_PROMPT + "Start from `.specs/features/billing/handoffs/orchestrator-03.md`.\n"
        self.session(300000, prompt=resumed)
        self.assertSays(self.fire(), "and stop")
        brief = CHILD_PROMPT.replace("Role: `builder`", "Role: `orchestrator`").replace("role `builder`", "role `orchestrator`")
        self.session(300000, prompt=brief)
        self.assertSays(self.fire(session_id="o"), "write `handoffs/orchestrator-NN.md`")
        # The role line written plain, with no backticks, reads the same: a first message that holds
        # only the standing orders, the role and an orchestrator's handoff file is a child's.
        plain = (f"Act as the review child of this run.\n\nRole: reviewer\n\nStanding orders: {ORDERS}\n"
                 "Start from .specs/features/billing/handoffs/orchestrator-03.md.\n")
        self.session(300000, prompt=plain)
        proc = self.fire(session_id="plain-child")
        self.assertSays(proc, "commit what is done", "and stop")
        self.assertNotIn("restart", proc.stderr)
        self.session(300000, prompt=plain.replace("Role: reviewer", "Role:  orchestrator"))
        self.assertSays(self.fire(session_id="plain-orchestrator"), "write `handoffs/orchestrator-NN.md`")
        # A prompt that names the standing orders and nothing else is told what a child is told.
        self.session(300000, prompt=f"Read {ORDERS} and build slice S3.")
        self.assertSays(self.fire(session_id="bare"), "and stop")

    # -- criterion 21: given once, again only after another 50,000 tokens ------------------

    def test_the_message_is_given_again_only_after_another_50000_tokens(self):
        said = []
        for tokens in (300000, 300000, 310000, 349999, 350000, 350001, 399999, 400000):
            self.session(tokens)
            said.append((tokens, self.fire().returncode))
        self.assertEqual(said, [(300000, 2), (300000, 0), (310000, 0), (349999, 0), (350000, 2), (350001, 0),
                                (399999, 0), (400000, 2)])
        state = self.cache / "cdv-harness" / "context-line" / "s1.json"
        self.assertEqual(json.loads(state.read_text()), {"told": 400000})
        # The first message of a session that crossed the line far past it counts from where it was given.
        self.session(431000)
        self.assertSays(self.fire(session_id="late"), "431,000")
        self.session(480999)
        self.assertSilent(self.fire(session_id="late"))
        self.session(481000)
        self.assertSays(self.fire(session_id="late"), "481,000")

    def test_each_session_is_told_by_itself_and_one_that_fell_under_the_line_starts_over(self):
        self.session(300000)
        self.assertSays(self.fire())
        self.assertSilent(self.fire())
        self.assertSays(self.fire(session_id="another/session"))
        self.assertSilent(self.fire(session_id="another/session"))
        self.assertEqual(sorted(p.name for p in (self.cache / "cdv-harness" / "context-line").iterdir()),
                         ["another_session.json", "s1.json"])
        # Compacted under the line, then past it again: the message is given again, not held for 50,000 more.
        self.session(90000)
        self.assertSilent(self.fire())
        self.assertFalse((self.cache / "cdv-harness" / "context-line" / "s1.json").exists())
        self.session(301000)
        self.assertSays(self.fire(), "301,000")

    def test_the_state_goes_under_the_home_cache_without_xdg_and_is_never_written_under_the_line(self):
        del self.env["XDG_CACHE_HOME"]
        self.session(299999)
        self.assertSilent(self.fire())
        self.assertFalse((self.home / ".cache").exists())
        self.session(300000)
        self.assertSays(self.fire())
        self.assertSilent(self.fire())
        self.assertEqual(json.loads((self.home / ".cache" / "cdv-harness" / "context-line" / "s1.json").read_text()),
                         {"told": 300000})
        self.assertFalse(self.cache.exists())

    def test_a_state_that_cannot_be_kept_or_read_never_silences_the_message(self):
        self.cache.write_text("a file where the cache folder would be\n")
        self.session(300000)
        self.assertSays(self.fire())
        self.assertSays(self.fire())
        self.cache.unlink()
        state = self.cache / "cdv-harness" / "context-line" / "s1.json"
        for text in ("not json", '["told"]', '{"told": "300000"}', '{"told": true}'):
            with self.subTest(state=text):
                state.parent.mkdir(parents=True, exist_ok=True)
                state.write_text(text)
                self.assertSays(self.fire())
                self.assertEqual(json.loads(state.read_text()), {"told": 300000})

    # -- criterion 22: a transcript that cannot be read ----------------------------------

    def test_a_transcript_that_cannot_be_read_says_nothing_and_exits_0(self):
        self.session(900000)
        self.assertSays(self.fire(session_id="readable"))
        cases = {
            "no transcript path": self.event(transcript_path=None),
            "an empty path": self.event(transcript_path="  "),
            "a path that is not text": self.event(transcript_path=["x"]),
            "a missing file": self.event(transcript_path=str(self.tmp / "gone.jsonl")),
            "a folder": self.event(transcript_path=str(self.tmp)),
        }
        for case, event in cases.items():
            with self.subTest(case=case):
                self.assertSilent(self.fire(json.dumps(event)))
        contents = {
            "empty": b"",
            "not json": b"this is not a transcript\n{ nor is this\n",
            "not text": b"\xff\xfe\x00\x01" * 400,
            "json that is not entries": b'["standing-orders.md"]\n3\n"standing-orders.md"\nnull\n',
            "entries of another shape": json.dumps({"type": "user", "message": "standing-orders.md"}).encode() + b"\n"
            + json.dumps({"type": "assistant", "message": ["usage"]}).encode() + b"\n",
            "a prompt and no request": (json.dumps(user(CHILD_PROMPT)) + "\n").encode(),
            "a line cut short": (json.dumps(user(CHILD_PROMPT)) + "\n" + json.dumps(assistant(900000))[:-40]).encode(),
            "nesting past the interpreter's depth": b"[" * 200000 + b"\n" + json.dumps(assistant(900000)).encode(),
        }
        for case, data in contents.items():
            with self.subTest(case=case):
                self.transcript.write_bytes(data)
                self.assertSilent(self.fire())
        if os.geteuid() != 0:
            self.session(900000)
            self.transcript.chmod(0)
            self.addCleanup(self.transcript.chmod, 0o644)
            self.assertSilent(self.fire())
            self.transcript.chmod(0o644)
        self.assertEqual(sorted(p.name for p in (self.cache / "cdv-harness" / "context-line").iterdir()),
                         ["readable.json"])

    def test_a_hook_input_that_is_not_an_event_says_nothing_and_exits_0(self):
        self.session(900000)
        for payload in ("", "this is not json {", '["a list"]', "null", "[" * 200000):
            with self.subTest(payload=payload[:20]):
                self.assertSilent(self.fire(payload))
        # Alone, with no helper beside it: it still exits 0 with nothing printed.
        alone = self.tmp / "alone" / "context-line"
        alone.parent.mkdir()
        shutil.copy2(REPO_ROOT / "hooks" / "context-line", alone)
        proc = subprocess.run([str(alone)], input=json.dumps(self.event()), text=True, capture_output=True,
                              cwd=str(self.tmp), env=self.env)
        self.assertSilent(proc)
        self.assertEqual(sorted(p.name for p in self.hooks_dir.iterdir()), ["context-line", "harness_hook.py"])

    def test_a_subagent_s_call_is_measured_on_its_own_transcript_or_not_at_all(self):
        # The transcript named for a subagent's call is its parent's: with no transcript of its own, nothing.
        self.session(900000, prompt=ORCHESTRATOR_PROMPT)
        self.assertSilent(self.fire(agent_id="a1"))
        own = self.tmp / "transcripts" / "agent-a1.jsonl"
        self.write([user(CHILD_PROMPT), assistant(299999)], path=own)
        self.assertSilent(self.fire(agent_id="a1", agent_transcript_path=str(own)))
        self.write([user(CHILD_PROMPT), assistant(300000)], path=own)
        self.assertSays(self.fire(agent_id="a1", agent_transcript_path=str(own)), "300,000 input tokens", "and stop")
        self.assertSilent(self.fire(agent_id="a1", agent_transcript_path=str(own)))
        # The parent is told by itself, and what it was told does not silence another subagent of its session.
        self.assertSays(self.fire(), "900,000 input tokens", "handoffs/orchestrator-NN.md")
        self.assertSilent(self.fire())
        other = self.tmp / "transcripts" / "agent-a2.jsonl"
        self.write([user(CHILD_PROMPT), assistant(900000)], path=other)
        self.assertSays(self.fire(agent_id="a2", agent_transcript_path=str(other)), "and stop")

    # -- door 4: the wiring --------------------------------------------------------------

    def test_it_is_wired_after_every_tool_call_ships_executable_and_names_no_host(self):
        core = json.loads((REPO_ROOT / "settings" / "hooks-core.json").read_text())
        entry = {"matcher": "*", "hooks": [{"type": "command", "timeout": 10,
                                            "command": '"$CLAUDE_PROJECT_DIR"/.claude/harness/hooks/context-line'}]}
        self.assertEqual(core["PostToolUse"].count(entry), 1)
        for event in ("PreToolUse", "PostToolUseFailure", "SessionStart"):
            self.assertNotIn("context-line", json.dumps(core[event]), event)
        listed = subprocess.run(["git", "ls-files", "-s", "hooks/context-line"], cwd=REPO_ROOT, capture_output=True,
                                text=True, check=True).stdout.split()
        self.assertEqual(listed[:1], ["100755"])
        source = (REPO_ROOT / "hooks" / "context-line").read_text()
        self.assertIn("DEFAULT_LINE = 300000\n", source)
        self.assertIn("REPEAT_AFTER = 50000\n", source)
        self.assertNotIn("mcp__", source)
        schema = (REPO_ROOT / "profile.schema.yaml").read_text()
        self.assertIn("\n  context_line:\n    type: string\n    required: false\n", schema)


if __name__ == "__main__":
    unittest.main()

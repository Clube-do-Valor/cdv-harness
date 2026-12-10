## House rules (cdv-harness)

This block is written by `harness sync` from the cdv-harness core. Change it in the core (`harness propose`), never here: the next sync overwrites it. The facts of this repository live in `.claude/harness/profile.yaml`, in the extensions under the profile's `extension_dir`, and in the rest of this file.

### The vendored core

- `.claude/skills/` (the house skills and the vendored third-party ones), `.claude/rules/core/`, `.claude/harness/bin/`, `.claude/harness/hooks/` and `.claude/harness/references/` are copies of the core, pinned by `.claude/harness.lock`, and the core hooks are wired in `.claude/settings.json` under `hooks.PreToolUse`, `hooks.PostToolUse` and `hooks.PostToolUseFailure`, beside the core's `env` (`PYTHONDONTWRITEBYTECODE=1`, so no vendored script leaves a `__pycache__`). The CI gate (`sh .claude/harness/bin/verify.sh`) fails a pull request that edits them. A change to them goes to the core first: `harness propose`, then a new tag and `harness sync`. An emergency commit that must touch them carries a `Harness-skip: <reason>` trailer.
- A fact of this repository that a core skill needs goes to the profile or to that skill's extension (`<extension_dir>/cdv-<skill>.md`), never into the vendored copy.

### Load context before editing

The code is the source of truth. What it cannot hold — external contracts, agreements with other teams, invariants and the tests that prove them, traps an agent already fell into — lives in the repository's rules and docs (the profile's `docs_dirs`, `area_cards_glob` and `adr_dir`). A doc that disagrees with the code is stale, not an authority. An "out of scope" or "not built" list is never a decision.

### Session hygiene

- **Waiting:** never `sleep N` in Bash. Wait on a long-running process with the host's wait tool named in `profile.wait_tool` (set in the local profile file of the machine), one per process; when it expires, re-arm it and say so. With `profile.wait_tool` missing or `none`, start the process in the background, end the turn, and read its output when the session is woken again.
- **Automatic notifications** (a fork source, a notification for a waiter that was killed, a teammate idle notice) carry no user text. Answer with one line at most, or not at all. Never re-explain the session state or ask the pending question again — the user did not speak.
- **Chrome MCP:** text before pixels. `get_page_text`/`read_page` first; screenshot only when layout matters; never navigate to or capture a `chrome-extension://` URL (the extension cannot see it). Heavy single-page apps freeze the renderer under repeated screenshots — one screenshot, then text tools.
- **Production** is read only through `.claude/harness/bin/prod-read` and written only through `.claude/harness/bin/prod-write` (the `cdv-prod` skill): a free-form `ssh` to a host of the profile's `prod_hosts` is blocked by the `prod-ssh` hook.
- **Investigating is not implementing.** In planning or debugging steps, probes are read-only one-line REPL queries (the profile's `cmd_tinker`), grep and file reads. No file is written — not in the app, not in a container's `/tmp` — before the user approves a plan. A probe that needs more than one line is asked for first.
- **Local stack:** when a local probe (a REPL query, a test, a request to the local app) fails because a container or the database is down and `profile.cmd_local_stack` is set, run that command and run the probe again; never report that you could not check. With `profile.cmd_local_stack` missing or `none`, say which service is down and the command that would start it, when the repository names one.
- **Slack drafts:** when `profile.voice_guide` is set (a path, in the machine settings file `~/.config/cdv-harness/machine.yaml` or the local profile file, never in the repository), read that file before writing any Slack draft, in a run or in a free thread, and write the draft as it says. With `profile.voice_guide` missing or `none`, take the voice from the developer's own last messages to that person.

### Working standards

**Search first, always.** Before a feature, search the docs (the profile's `docs_dirs`), `.claude/rules/`, `.claude/skills/` and `.claude/harness/references/` for documentation, a rule or a skill that covers it — without asking first.

**Start a feature with `cdv-kickoff`.** It reads the request, proposes the run profile (track, mode, chain, roles) and runs the chain; small work gets one line and no question. **Plan with `tlc-spec-lean`** (`.specs/features/<slug>/`), vendored in `.claude/skills/`.

**Cards:** every plan is a task card: the approved plan is a child page of the card, and the card follows the card contract that `cdv-notion-ticket` owns (`.claude/skills/cdv-notion-ticket/references/card-contract.md`; `cdv-notion-project` for a project page). The request zone (`## Pedido`, or a project's request toggle) holds the words of who asked and is never rewritten. A write to a card, by a skill or by a free request, is checked by the `card-check` hook, which puts its findings beside the tool result in the same turn.

**Tests:**
- Every change that introduces new behavior, wiring, validation rules, service logic, or API surface MUST ship with tests in the same PR.
- Tests are not deferrable to a follow-up PR, even when the change feels "schema + wiring only" — migrations that wire up new payload fields require a feature test exercising the new endpoint shape.
- Defensive checks in services (e.g., "only stamp X when payload has Y") require coverage of both branches.
- A PR description that says the tests come in a follow-up PR is a blocker; stop and add the tests before requesting review.
- The counterpart: a rule is tested once, at the layer that owns it, not again per screen or endpoint; a new test must fail when the code it covers is broken. Full list: `.claude/rules/core/cdv-tests.md`, "What not to test".
- An agent never deletes or weakens a test without the developer's approval: it proposes the cut and names the test that still covers the behaviour.

**Commits:** use [Conventional Commits](https://www.conventionalcommits.org/) in English, with a scope (`feat(scope): ...`, `fix(scope): ...`, `refactor:`, `docs:`, `chore:`, `ci:`, `test:`). Describe intent, not the file changed. Never add a `Co-Authored-By` trailer. Push only feature branches (the profile's `branch_prefixes`), never with `--force`.

**Language:** the profile's `language_code` is the default for everything an engineer types — classes, enum case names, methods, variables, columns, component filenames, tests, config keys, commits and docs. One concept has one name, in one language: mixed-language identifiers are prohibited, and there is no "established business term" exception. The profile's `language_ui` is allowed only in user-facing copy, in URL paths already published, in external contract field names quoted as string literals, and in already-persisted data values. Full rule with examples: [naming-language.md](.claude/harness/references/naming-language.md).

**Ephemeral files:** the root files the skills write and never commit (the profile's `ephemeral_patterns`: `*-pr.md`, `QA-*`, `HANDOFF-*`, `handoff-*`, `decisions-*`, `delivery-*`, review directories) and the run folder (`.specs/features/<slug>/`, or `RUN-<slug>/` with no plan) are ignored by git and deleted after the merge.

**Subagents:** every child (native or delegated) names its model from the role table of the profile (the `role_<role>` lines: account, model alias, effort) — never inherited; the `require-model` hook refuses a child with no model. Use Fable only when the user names it.

**Personal data:** e-mail addresses appear in clear as a work identifier in debugging, QA and reports; other personal data stays masked.

**When finishing a task, state:**
- What changed and which files are central to the change
- Which business rules were assumed
- The functional impact and risk of any behavior change
- Which validations were executed or remain pending

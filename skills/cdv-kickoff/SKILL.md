---
name: cdv-kickoff
description: >
  Start a feature or a fix larger than a one-liner with one command - read the request (a card link,
  a chat thread, a brief) and the repository, propose the run profile through its scripts (track
  small/medium/big/urgent, chain, roles, optional steps, what happens after the pull request), ask
  one question screen (track, optional steps, after the pull request; on small only the after-PR
  question), write and validate the run profile, then run the chain
  (grilling, tlc-spec-lean plan, build, the tlc review and the code review together, one fix pass,
  browser QA, PR, pipeline, card)
  with no prompt per stage, stopping only where the profile says. Triggers on "start this feature",
  "kickoff", "/cdv-kickoff", "começa essa feature", "vamos fazer esse card", or a hand-off from
  cdv-debug or cdv-grilling. Do NOT use for a pure root-cause investigation with no build
  (cdv-debug), an open interview (cdv-grilling), a review of an existing branch (cdv-code-review), or
  a factory run (cdv-factory-small-feature).
metadata:
  version: 0.2.0
  owner: augusto-henriques
---

# Kickoff

Turn a request into a written run profile, then run the chain from it. The profile decides; this
text holds the conversation. Every value of the profile comes from `propose_profile.py`, every gate
from a script's exit code, so a child started on any account works from the same file.

The scripts live in `.claude/skills/cdv-kickoff/scripts/` and run with `python3` from the
repository root:

| Script | Does | Exit |
| --- | --- | --- |
| `propose_profile.py --signals <file> [--answer key=value ...] [--out <file>]` | the proposed run profile on stdout, or in the `--out` file | `0`, `2` a signal missing or outside its set |
| `run_profile.py validate <file>` | one line per error, naming the key | `0`, `1` invalid |
| `run_status.py start\|done\|retry <stage> [--child <id>] [--waiting <what>] [--line <text>]`, `run_status.py show` | the order (`verify` and `review` together, `fix` after both), the Verifier cap, the retries, one line per stage; each change rewrites the machine's status page | `0`, `2` unknown stage, `3` refused |
| `role_target.py <role> [--run <file>] [--named-by-user]` | JSON target of a role: provider, model, effort | `0`, `2` a key not declared |
| `run_place.py check`, `run_place.py launch --signals <file> --request <file> [--answer <text> ...]`, `run_place.py move --run <file> [--prefix <prefix>] [--fallback]` (or `move --early --feature <slug> --request <one line>`), `run_place.py adopt --run <file>` | where the run lives: whether this checkout's harness is older than the default branch's, whether the request belongs to another repository (then the launch handoff file), how the run goes into its fresh worktree (`place: host`, `cut`, `stay` or `here`), and the run profile and work folder brought into the worktree | `0`; `check`: `3` older; `launch`: `3` another repository; `adopt`: `3` two run profiles; `2` a bad argument |
| `brief.py render <role>` | the brief a child starts from, naming the worktree it works in | `0`, `2` no run profile |
| `brief.py orders` | writes `standing-orders.md` and `handoffs/` into the work folder; keeps a `standing-orders.md` already there | `0`, `2` no run profile |
| `away.py decide --question <text> --option <o> ... [--recommended <o>] [--chosen <o> --judge <id>] [--folder <dir>]` | while away, takes the recommended option (or a judge's) and appends it to `decisions.md` of the work folder | `0` taken, `2` no recommended option (a judge decides) or a bad option, `3` the developer is here |
| `away.py approve-plan --judge <id>` | while away, rewrites the run profile with `approved_by: judge` and `after_pr: stop` and logs the approval | `0`, `3` the developer is here |
| `away.py back` | once the developer is back, one list of every decision logged since the last list | `0`, `3` still away |

`run_status.py`, `brief.py` and `away.py` take `--run <file>` before or after the subcommand.

The status page: every `run_status.py` command that changes a stage rewrites `runs.json` and
`runs.html` in `~/.local/state/cdv-harness/` (`$XDG_STATE_HOME/cdv-harness/` when that is set), one
row per run of every repository on the machine: stage, child, since, what the run waits on the
developer for and its last line. Pass `--waiting <what>` when the stage now waits on the developer
(a stop, a question) and `--line <text>` with your status line; a run whose chain is complete keeps
its row with `stage: done`.
A run whose merge or deploy ended without its card moment (`after_pr.py run` exited `4`) shows on the page as `waiting: card` until the card holds that moment.

## While the developer is away

The developer says they are away with `harness away on --until <time>` (an ISO time, or `+<hours>h`)
from any session. The flag is machine-wide and holds its expiry, so it goes off by itself;
`harness away off` ends it sooner and `harness away status` says which. `away.py` reads it:

- Before every question dialog, the Step 3 screen included, run `away.py decide --question <text> --option <option> ... --recommended <the recommended option>`, one call per question (with `--folder <work folder>` while there is no run profile yet).
- Exit `3` means the developer is here: ask the dialog as usual.
- Exit `0` means the developer is away: no dialog is asked, the recommended option is taken and appended to `decisions.md` of the work folder, and the run goes on with it.
- When a question has no recommended option while away, `away.py decide` exits `2`: start a judge child (role `judge`, target from `role_target.py judge`) with the question, its options and the evidence, then run `away.py decide` again with `--chosen <the judge's option> --judge <child id>`, which logs it.
- While away, the stop `plan-approval` is answered by a judge child: when the plan is ready, start a judge child (role `judge`) with the plan and the request, and on its approval run `away.py approve-plan --judge <child id>`.
- `away.py approve-plan` rewrites the run profile with `approved_by: judge` and `after_pr: stop` and logs the approval; then run the plan approved moment and start the build at once. A judge that does not approve gives its reasons: revise the plan and start a new judge child.
- While away, the screenshot gallery is no stop: `qa_gallery.py show` exits `3`, appends the gallery it did not show to `decisions.md` (so the list the developer gets when back carries it), and the run goes on to the pull request.
- A plan a judge approved is built up to the open pull request and no further: the merge, the deploy and every production step wait until the developer is back and has read the plan.
- At the start of every orchestrator turn, a fresh session's included (after `run_status.py show`), run `away.py back`: once the flag is off it prints one list of every decision logged while the developer was away, which you give the developer before anything else, and each list is given once (exit `3` while still away).

## Step 0 - Load the profile and the extension

1. Read `.claude/harness/profile.yaml`, then, when present, the machine file
   `~/.config/cdv-harness/machine.yaml` (`$XDG_CONFIG_HOME/cdv-harness/machine.yaml` when that is
   set; its keys win), then, when present, `.claude/harness/profile.local.yaml` (its keys win over
   both). Stop when `profile.yaml` is missing: this skill runs only inside a consumer repository.
2. Read `<profile.extension_dir>/cdv-kickoff.md` when it exists. The extension only adds or
   restricts; where it and this skill differ, the extension wins for this repository.
3. Run `python3 .claude/skills/cdv-kickoff/scripts/run_place.py check`. Exit `0`: go on to Step 1.
   Exit `3` means this checkout's harness `ref` is older than its default branch's: before Step 1, name the feature's slug from the request's title, without reading further, run the `run_place.py move --early --feature <slug> --request <one line>` command it prints, and do what its `place:` line says (the cases of Step 4), so the request is read and the screen is asked from the current harness.

Below, `profile.<key>` is a value from the profile. A key that is missing or `none` means the
repository does not have that thing: skip the step that needs it.

The host tools `profile.delegate_tool`, `profile.restart_tool`, `profile.wait_tool`, `profile.worktree_tool` and `profile.launch_tool` take their value on this machine from the machine file, which every checkout and worktree reads (or from the consumer's local profile file, `.claude/harness/profile.local.yaml`, ignored by git), and the core ships each as `none`; `harness doctor` names each one still unset: this skill names no host's tool, and a key left `none` takes the fallback written where the key is used.

## Step 1 - Read the request and the repository, fill the signals

Read the request whole (the card with its comments, the thread, the brief) and the code it touches.
When a run starts from a card, read it with its open comments through the `cdv-notion` client (`notion fetch <card> --discussions`), taking the request from `## Pedido` and the criteria from `## Entrega`, both inside the toggle `Para o agente`, when the card has them.
Search the docs first, always. From what you read, fill the signals object. The signals are facts,
not questions: never put them to the developer as a form, and never decide a default yourself - a
signal you cannot settle from the evidence takes the value the evidence supports best, and the
profile itself always comes from `propose_profile.py`.

| Signal | Value |
| --- | --- |
| `feature` | the kebab-case English slug of the work |
| `intent` | `investigate` when the developer asked a question or a diagnosis, otherwise `build` |
| `files_estimate` | how many files the change touches, from the code you read |
| `migration` | `none`, `schema` (structure only) or `data` (rows change) |
| `new_screen`, `screen_audience_other` | a new screen; its users are not the developer |
| `changes_existing_screen`, `appearance_decision` | an existing screen changes; how something looks is to be decided |
| `external_integration` | the external systems the change talks to, as a list (empty when none) |
| `external_integration_changed` | the change writes to one of them or changes what is exchanged with it (fields, format, events); `false` when it only reads |
| `access_kernel`, `money_or_contract`, `one_way_door` | the change touches access or permission, money or a contract, or something hard to reverse |
| `repositories` | the repositories that change, as a list of their names (each one's `profile.repo_name`; this repository's own name when only it changes) |
| `origin`, `waiting_reply` | `card`, `chat-thread`, `brief` or `direct`; someone is waiting for an answer |
| `owner_must_validate` | a business rule someone must confirm before the build |
| `no_precedent` | nothing like it exists in the code yet |

Save the object as `signals.json` in the work folder (Step 4) and keep it: it is the record of why
the profile is what it is.

Then save the request word for word as `request.md` beside it and run `python3 .claude/skills/cdv-kickoff/scripts/run_place.py launch --signals <work folder>/signals.json --request <work folder>/request.md`, with one `--answer <text>` per answer the developer already gave:

- Exit `0`: this repository is among the ones the `repositories` signal names, so the run stays here: go on to Step 2. A feature that changes two repositories is one card with one plan and one pull request per repository, each plan its own run in its own repository.
- Exit `3`: the request belongs to another repository than this thread's (the `repositories` signal names it, and not this one), and no run is driven here with another repository's profile. The script wrote `handoffs/launch-01.md` in the work folder (the request word for word, the answers given, the signals): call `profile.launch_tool` with that repository's project, a fresh worktree from its default branch and the message the script printed, then end this thread as Step 6 says of a thread the run left.
- With `profile.launch_tool` `none`, the script prints the handoff file's path and the one line to paste in a thread of the other repository: give the developer both and stop the run there.

## Step 2 - Propose

Run `python3 .claude/skills/cdv-kickoff/scripts/propose_profile.py --signals <work folder>/signals.json`.
Exit `2` names the signal that is missing or outside its set: fix the signal, never the script's
output. The output is the proposed run profile.

## Step 3 - The screen

State the track in one line first, with the two or three signals that set it, so a wrong track is
corrected before anything runs. Then give the one-line summary of the run: the track, the QA, what
happens after the pull request, and how it runs. The one-line summary says the run is "plan, then
build" on every track (on small and urgent, which have no plan file, the request and the
developer's answers are the plan). When the developer says "step by step", now or at any later
point, run `propose_profile.py` again with `--answer mode=step-by-step` and write the run profile
again: every stage then becomes a stop.

The screen never asks `mode` or `workspace`: the mode is "plan, then build" unless the developer
says "step by step", and every run is built in a fresh worktree (`propose_profile.py` always
proposes `workspace: worktree`).

- On a small track, ask only the `after_pr` question, in a single `AskUserQuestion` call, then go
  on to Step 4. The developer corrects any other value in a free message.
- On a medium, big or urgent track, ask one question screen of at most three questions in a single `AskUserQuestion` call: `track` (with `urgent` among its options), the `optional` steps (multi-select) when any is proposed, and `after_pr`.
  Read [interview-principles.md](../cdv-grilling/references/interview-principles.md) before
  writing it.
- `urgent` is never proposed: the developer chooses it, on the screen or in the request (then run
  `propose_profile.py` again with `--answer track=urgent` before the screen). Its option says what
  it gives: no plan file (the request and the answers are the spec), the build in this session,
  the tlc review and the code review together, browser QA only when a screen changes, then the
  pull request.
- The `after_pr` question is asked on every track, small and urgent included, before the build starts: stop at the open pull request (`stop`), merge when the pipeline is green (`merge-when-green`), or merge and deploy (`merge-and-deploy`).
- When the developer gives a merge-and-deploy sentence (on the screen, in the request or at any later time), run `propose_profile.py` again with the screen's answers plus `--answer after_pr=merge-and-deploy` (or `merge-when-green`) and `--answer after_pr_sentence=<the developer's words>`, the developer's words unchanged, then write the run profile again and validate it.
  An option picked on the dialog is recorded with the option's label as the sentence. A merge
  with no sentence exits `2`.
- With `approved_by: judge` (a plan a judge approved while the developer was away) `after_pr`
  stays `stop`: the merge and the deploy wait until the developer has read the plan, and both
  `propose_profile.py` and `run_profile.py validate` refuse any other value, naming `after_pr`.
- The recommended option of every question is the proposed value, labelled as recommended, with
  the signal behind it in one line.
- Each option carries its consequence in one line: what the developer gets, what it costs, what
  stops. A consequence you inferred from the code, and did not read or hear, says `inference` and
  names its evidence (`path:line`).
- The question carries its own context: the dialog may be the only thing the developer sees.

When the screen is answered, run `propose_profile.py` again with one `--answer key=value` per
answer that differs from the proposal (`--answer optional=slack-draft,validation-page` for a
list, `--answer optional=none` when the developer declines every optional step): the script derives every key that follows from an answer, so a changed track also changes
the mode, the rounds and the review. A free-text answer that names no profile value is a decision
for the plan: carry it into the grilling.

## Step 4 - Write and validate the run profile, then place the run

When the screen is answered (on a small track, its one `after_pr` question), write the run
profile file from the script's output, unedited:

- with a plan (`planning: tlc-spec-lean`): `.specs/features/<feature>/run.yaml`, the work folder
  being `.specs/features/<feature>/`;
- without one: `RUN-<feature>.yaml` at the repository root, the work folder being `RUN-<feature>/`.

Both must be ignored by git (`git check-ignore <path>`); when one is not, stop and say which
pattern `profile.ephemeral_patterns` lacks.

Then run `python3 .claude/skills/cdv-kickoff/scripts/run_profile.py validate <file>`. No stage starts until `run_profile.py validate <file>` exits `0`; on exit `1` fix the line it names and validate again.

Then, before any stage starts, run `brief.py orders`: it writes `standing-orders.md` (the core's [template](references/standing-orders.md)) and the `handoffs/` folder into the work folder, and keeps a `standing-orders.md` already there.
Every child's brief points at that file, and a rule the developer adds while the run is open goes
at its end, so the next session and every new child carry it.

Then place the run. Every run that builds lives in a fresh worktree, on a new branch `<prefix>/<feature>` (a prefix of `profile.branch_prefixes`) cut from the freshly fetched `profile.default_branch` of the remote, whatever its track, before any stage starts.
Run `python3 .claude/skills/cdv-kickoff/scripts/run_place.py move --run <run profile>` (with `--prefix <prefix>` when the branch is not a `feat`), and do what its first line, `place:`, says:

- `place: host` (`profile.worktree_tool` is set): write the handoff file it names (`handoffs/orchestrator-NN.md`: the request, the screen's answers, what is next), call `profile.worktree_tool` with the branch `<prefix>/<feature>` it prints, from the remote default branch, and its continuation message, which names the run profile, the standing orders and the handoff file, and end the turn.
  This same thread then goes on in the worktree with a fresh context: its first action is the `run_place.py adopt --run <file>` the message names, which brings the run profile and its work folder into the worktree.
  When the call fails, run the `--fallback` command the script printed and take the case it prints.
- `place: cut` (`profile.worktree_tool` is `none`): cut the worktree from this session with the commands it prints, through `profile.worktree_setup_script` when present, run the `adopt` command it prints, and go on from the worktree in this same session.
- `place: stay`: this thread already works in a worktree that holds nothing of its own (a thread `profile.launch_tool` started, or one moved before Step 1): run the commands it prints (a fast-forward, the branch's name) and stay.
- `place: here`: an investigation builds nothing, so it has no worktree.

`profile.worktree_setup_script` is the repository's one step that fetches, cuts the worktree and prepares it (dependencies, environment file, local profile), called as `<script> <branch>` from the main checkout; it prints the worktree's path on its last line.
With `profile.worktree_setup_script` `none`, the commands are `git fetch origin <profile.default_branch>`, then `git worktree add -b <branch> ../<profile.repo_name>-<feature> origin/<profile.default_branch>`, both on the main checkout.
A setup script that fails is a mechanical step: run the two git commands instead, note it in the work folder and go on.
From then on the run works in that worktree: the work folder (with `signals.json`), the run profile, the skills and the scripts are read and written there, every child is started from there, and the main checkout is never built in.

## Step 5 - Mode `investigate`

Load `cdv-debug` when the question is about a failure, and answer directly from the code and the
data otherwise. The run ends in a report (the stop `report`): no plan, no branch, no pull request,
unless the developer then asks for one - then start again at Step 1 with `intent: build`.

## Step 6 - Run the chain

You are the orchestrator. The chain is the run profile's `chain`, in its order:

| Stage | Who runs it | Role | Loads |
| --- | --- | --- | --- |
| `research` | a child | `research` | `cdv-research-round` |
| `grilling` | this session, with the developer | `orchestrator` | `cdv-grilling`, from the request and `signals.json` |
| `plan` | this session | `orchestrator` | `tlc-spec-lean`, Plan phase, ending at the stop `plan-approval` |
| `build` | a child (`builder: child`), or this session (`builder: inline`) | the run profile's `builder_role` | `tlc-spec-lean`, Build phase (with no plan: the change and its regression test) |
| `verify` | a fresh child, never the author | `verifier` | `tlc-spec-lean`, Review phase: the tlc review, once |
| `review` | a fresh child, at the same time as `verify` | `reviewer` | `cdv-code-review`, bugs and regressions only, once |
| `fix` | one child, after both reviews | `fixer` | `cdv-apply-review`, both lists, one commit per finding |
| `qa` | a child | `qa` | `cdv-qa` |
| `finalize` | this session | `orchestrator` | `cdv-finalize`, which opens the pull request through `cdv-open-pr` |
| `watch` | this session | `orchestrator` | `watch_pipeline.py`, through `cdv-finalize` |
| `ticket` | this session | `orchestrator` | `cdv-notion-ticket` |

For each stage:

1. `run_status.py start <stage>`. Exit `3` means it is not this stage's turn, or the stage is
   skipped or capped: read `run_status.py show` and start the stage it says is next. A stage the run
   profile skips (`none` or `0`) never runs.
2. For a child: `role_target.py <role> --run <run profile>` gives the provider, the model and the
   effort; `brief.py render <role>` gives the brief, to which you add the stage's task in a few
   lines. Exit `2` names the profile key to declare: stop and ask for it, never guess a model.
   The child's first message holds that brief itself, or at least the path of the run's
   `standing-orders.md` and the child's `Role:` line: the `context-line` hook knows a session of a
   run by the standing orders its first prompt names, and tells it to hand off at
   `profile.context_line` (300000 input tokens by default).
3. Start the child with `profile.delegate_tool`, naming the provider, the model and the effort of
   the target. Start every `profile.delegate_tool` child from the run's worktree, the path its brief names on the `Worktree:` line: with no isolation of its own (or with the worktree's project, where the host asks for one), never in the main checkout and never in another repository's checkout. Where `profile.delegate_tool` is `none`, run each child stage as a native subagent on the model of the role (the `model` of `role_target.py`), never on an inherited model.
4. When the stage's result is back and its gate is green, `run_status.py done <stage> --child <id>`.
   With no finding in either review, record `fix` as started and done at once.

Rules of the run:

- In `plan-then-build` and `autonomous` mode, when a stage ends, start the next stage at once, without a prompt from the developer: the only waits are the run profile's `stops`.
- In `step-by-step` mode every stage is a stop: say what the stage did and what the next one will do, and wait for the developer.
- When the stop `plan-approval` is answered, on every track that has a plan and before the build starts, run the plan approved moment of `cdv-notion-ticket` (`**O que muda:**`, the delivery zone, the plan page, the in progress status); if no card exists, ask once whether to create it. In a mode that has no such stop (`autonomous`, `step-by-step`) the plan is approved when the `plan` stage ends, and the same moment runs then, before `build`. On a track with no plan, a run that started from a card runs that moment when the `build` stage starts (`## Entrega` with no `**Plano:**` line and no plan page); on a track with no plan and no card, nothing is asked and nothing is written here.
- On every track that has a plan, the approved plan goes to a child page of the task card (`Plano técnico: <card title>`, written by `cdv-notion-ticket`), and is never added to a commit: the working copy stays in `.specs/features/<feature>/plan.md`, which git ignores, and the page is rewritten as the current state when the plan changes during the build.
- When the plan holds more than one delivery that could ship alone, or more than about a week and a half of work, say so at the plan stop and leave the split to the developer.
- When the `ticket` stage ends, `card_contract.py check <card>` (in `cdv-notion-ticket/scripts/`) has exited `0`, or its findings are in the run's final report.
- When the approved plan lists a one-way door in its `Landing` table, switch the run profile to `builder_role: builder_risk` (and validate it again) before you dispatch the builder.
- After the build, start one tlc review (`verify`) and one code review (`review`) together, two fresh children on the same commit. Record both with `run_status.py start verify` and `run_status.py start review`: the two run at the same time, and `run_status.py start fix` exits `3` until both are done. `fix` is skipped only when both reviews are. When both have reported, start one fixer with both lists: the tlc review's `review.md` and the code review's directory. There is no second review: neither review runs after the fixes, and a second `run_status.py start verify` exits `3` and marks the stage `capped`. Write each open item the fixer leaves, tagged `defect` or `proof-gap`, into the pull request description with the fixer's reason; with the stage `capped` or not, go on to the QA.
- When the `qa` stage ends, run `qa_gallery.py show` (in `.claude/skills/cdv-qa/scripts/`): when it exits `0` (a screen changed and the developer is here), show the developer the screenshot gallery it wrote (`gallery.html` in the work folder) and wait for one answer before the pull request, with the stop on the status page through `run_status.py done qa --child <id> --waiting "the screenshot gallery"`; exit `3` is no stop (no screen changed, or the developer is away).
- When the `qa` stage ends and the run has a card, once the gallery is answered fine (or at once when it is no stop), run `qa_report.py upload` and the screenshots write of `cdv-notion-ticket`, which places the block it prints under `**Telas:**` on the card; a screenshot that could not be uploaded is a line of that block, and the run goes on.
- Record that one answer with `qa_gallery.py answer --fine`, or with `qa_gallery.py answer --problem <the developer's words>` when it names a problem: the problem goes to one fixer child with the developer's words, then a QA child takes the re-shot of the steps the fix touches, and `qa_gallery.py show` runs again.
- `finalize` starts only when `qa_gallery.py ready` exits `0` (the gallery answered fine, or no stop); a run whose `qa` stage is skipped has no gallery.
- While the developer is away (`harness away`), stop and ask before any step that sends something to a person or a live automation, writes in production or deploys, whatever the mode and whatever the brief says: the question waits for the list they get when back, and the only merge or deploy that runs is the one `after_pr` holds from the developer's own sentence.
- The only external records a run creates unattended are its own test records (`unattended: own-test-records`), named with `profile.qa_test_marker` and deleted at the end.
- A child that dies (memory, usage limit, restart) leaves its stage `running`: `run_status.py retry <stage> --child <new id>` and start one resume child from its handoff file (or its last commit), the status and its brief. `retry` takes only a `running` stage (a `done` stage or another Verifier round exits `3`), and the third retry of a stage exits `3`: three children of one stage have died, so the stage itself is in question, a decision that is the developer's: put it to the developer through the question dialog with the three handoff files.
- Each optional step of the run profile runs from its recipe in `references/optional/<step>.md` of this skill, at the point the recipe names: [slack-draft](references/optional/slack-draft.md), [mock-before-after](references/optional/mock-before-after.md), [blind-judges](references/optional/blind-judges.md), [validation-page](references/optional/validation-page.md).
- After every stage, print the stage's line of `run_status.py show`, so "where are we?" has an answer without a question.

Handoffs, restarts and stops (the standing orders of the work folder say the same to every child):

- At each stage boundary, write `handoffs/orchestrator-NN.md` in the work folder (HEAD, clean tree or not, the tests run with their result, what is next, what was not done), restart this thread with a fresh context through `profile.restart_tool` (one message naming the standing orders, the run profile and the new handoff file), and end the turn.
  The next session starts by itself: its first action is `run_status.py show`, whose stage wins
  over what a handoff file says, and it goes on with the next stage.
- When the restart call answers with an error, send it once more. When `profile.restart_tool` is `none`, or the restart fails twice, go on with the next stage in this session and say so in the status line.
- Never end a turn to ask the developer how to continue: a handoff or a restart is never a reason to wait for the developer.
- A finished child is never sent a second message: more work starts a new child from its handoff file (`handoffs/<role>-NN.md`). The review, the code review and QA never run in a builder's session.
- Do not poll a running child: end the turn, and its report wakes this session.
- A run stops only at the stops of its run profile, for a decision that is the developer's (through the question dialog), and at its end. A handoff, a restart, a worktree to cut or a child that failed is never a stop: when a mechanical step fails, take its fallback, note it in the work folder and go on.
- When `profile.launch_tool` starts the run in a thread of another repository (Step 1), this thread's last message says that it is finished, names the thread that now runs the work as the orchestrator, and says that nothing will come back to it; from then on it relays nothing, no question and no status.
- A run of this repository never leaves its thread: `profile.worktree_tool` moves the thread itself into the run's worktree, and with `profile.worktree_tool` `none` the worktree is cut from this thread and the run goes on in it.
- A step of a few tool calls (a card write, a Slack draft, a merge, a pipeline read) is done by this session, the orchestrator, never by a child.

With `after_pr: stop` the run ends at the open pull request: its description carries the review
result, the QA steps with their screenshots, what stayed open after verification and the pipeline
status. Merge, deploy and production steps then belong to `cdv-rollout`, after the developer says
the pull request merged.
The run goes past the pull request only on `merge-when-green` or `merge-and-deploy`, values recorded from the developer's own sentence and never on a plan a judge approved, which is always `stop`: then `cdv-rollout` runs `after_pr.py run` (wait for the pipeline, merge, and for a deploy the tag and the production steps).
After its merge and after its deploy `after_pr.py run` exits `4` and names the `cdv-notion-ticket` moment to run next (merged, deployed): write it on the card and run the script again, since the run is not over while the card owes a moment.

## The final report

When the run ends, the final report carries a fixed block of four lines, tlc review, code review, QA and pipeline, each with its result (or `skipped` when the run profile skips it):

```text
tlc review: <findings found, fixed, left open>
code review: <findings found, fixed, left open>
QA: <steps walked, screenshots, problems>
pipeline: <green, red, or not run, with its link>
```

Then it lists `findings.md` of the work folder, and asks for each finding, in one question screen, the developer's choice: a task in the project, a helpdesk ticket, or nothing.
A run creates no card for a problem outside its task: a child writes it to `findings.md` as one
numbered line, and the choice above is the only place it goes further.

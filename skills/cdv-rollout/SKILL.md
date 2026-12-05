---
name: cdv-rollout
description: >
  After a pull request is merged or deployed - close the card through cdv-notion-ticket (its closing
  and the status of that event, a comment per production step), then list
  the production steps the deploy does not run by itself (migrations run by hand, configuration,
  backfills, flags, a worker restart, a data fix) and take the developer through them one per
  question, each read through cdv-prod and each write through its protocol. Triggers on "mergeou",
  "merged", "foi pro ar", "deployed", "subiu em produção", "o que falta em produção?", "rollout
  dessa feature". Also runs a kickoff run's after-PR answer (after_pr.py: wait for the pipeline,
  merge, tag) and offers the cleanup of the run's worktree. Do NOT use to merge, tag or deploy
  without the developer's word (a sentence in the run profile counts), before the pull request
  exists (cdv-finalize), or for an investigation in production (cdv-debug with cdv-prod).
metadata:
  version: 0.2.0
  owner: augusto-henriques
---

# Rollout

What happens after the pull request, on the developer's word. The card follows the events; the
steps the deploy does not run by itself are done one at a time, each one asked.

## Step 0 - Load the profile and the extension

1. Read `.claude/harness/profile.yaml` and, when present, `.claude/harness/profile.local.yaml` (its
   keys win). Stop when `profile.yaml` is missing: this skill runs only inside a consumer
   repository.
2. Read `<profile.extension_dir>/cdv-rollout.md` when it exists (the repository's deploy, its
   tags and its production habits). The extension only adds or restricts; where it and this skill
   differ, the extension wins for this repository.

Below, `profile.<key>` is a value from the profile. A key that is missing or `none` means the
repository does not have that thing: skip the step that needs it.

## The run's after-PR answer

A kickoff run records what happens after its pull request in the run profile: `after_pr`, set
from the developer's own sentence (`after_pr_sentence`). With `stop`, a missing key or a plan a
judge approved (`approved_by: judge`), nothing here runs: the merge waits for the developer's word.

- When the pull request is open and the run profile says `merge-when-green` or `merge-and-deploy`, run `after_pr.py run` (`.claude/skills/cdv-rollout/scripts/after_pr.py run --pr <N> --branch <branch> --run <run profile>`) and follow its last line.
- The script does the steps in this order and stops at the first that fails: it waits for the
  pipeline, merges through `bb pr merge` (or `gh pr merge`), and with `merge-and-deploy` pushes
  the version tag that `profile.rollout_tag_pattern` and `profile.rollout_tag_bump` give
  (`after_pr.py next-tag` prints it without pushing).
- Pass `--card <key or url>` on the first call, the card the pull request's `🏷️ Ticket` section links, or `--card none` when the pull request was opened without one: where `profile.ticket_system` is `notion` and neither is given, the script exits `2` before it merges anything.
- Exit `4`: the merge or the deploy owes the card its moment, so run the merged or deployed moment of `cdv-notion-ticket` that the `next: card` line names (Step 1) and run `after_pr.py run` again, which exits `4` until `card_contract.py check <card> --moment <moment> --after <time>` exits `0` and only then goes on to the tag or to the production steps. `<time>` is when the merge or the tag happened, kept by the script: the check passes only for a card at that status and edited after it, so write the moment even when the status is already right.
- The script keeps what it did in `after-pr.json` of the run's work folder, so a later call neither waits for the pipeline nor merges nor tags again.
- Pass `--card-skip <reason>` only when `cdv-notion-ticket` left the status waiting for a pull request of another repository, or when Notion cannot be reached: the script goes on without the moment that is owed, and the reason goes in the run's final report. A skipped moment stays visible: the status page shows `waiting: card skipped (<moment>)` and every later call prints a `card: skipped` line before its `next:` line, until the card's check passes for that moment.
- Its last line starts with `next:`: `next: stop` ends the run there; `next: stop at the merge` says why no tag went out (with no `profile.rollout_tag_pattern` the run stops at the merge), and you tell the developer so; `next: the production steps of cdv-rollout` means the merge is the event of Step 1, then the production steps of Step 2.
- Exit `3`: the pipeline has not ended. Wait for it (`profile.wait_tool`, or in the background)
  and run the script again. Exit `1`: the pipeline is red or the merge or the tag was refused, and
  nothing after that step ran; a red pipeline is fixed in the same pull request (`cdv-finalize`)
  before the script runs again.

## Step 1 - The event moves the card

When the developer says the pull request merged or deployed, call the closing moment of `cdv-notion-ticket`: `**O que muda:**` rewritten as 1 to 3 items of what changed, and the status of that event.

- A run's own merge and deploy are that event too: when `after_pr.py run` exits `4` with a `next: card` line, call the same moment for the event the line names (merged after the merge; deployed once the deploy the tag started has ended), without waiting for the developer to say it.

- The card is the one the pull request's `🏷️ Ticket` section links; with `profile.ticket_system`
  `none` there is no card. While the card lists a pull request of another repository that has
  not reached the same event, `cdv-notion-ticket` leaves the status and says which one it waits for.
- Only the developer's word starts a move: never infer a merge or a deploy from the branch, and
  never merge, tag or deploy yourself unless the developer says so for that action (the run
  profile's `after_pr` with the developer's sentence is that word, for its own steps).
- After a deploy, confirm it landed before Step 2: `.claude/harness/bin/prod-read
  --migrate-status` through `cdv-prod` shows the branch's migrations as run.

## Step 2 - The production steps, one per question

Read the pull request's `## 🚀 Pós-deploy` section, the approved plan and the diff (migrations
the deploy does not run, configuration keys, backfill commands, feature flags, queue restarts,
scheduled jobs that need a first run, data fixes). Then list the production steps that are not automatic and ask them one per question, in the order they must run, each with its exact command and what it changes.

- Each question is labelled `[PRODUCTION]` and offers: run it now, the developer runs it, or
  wait (with the time to come back, when the step depends on a scheduled job).
- A read the step needs goes through `cdv-prod` (`.claude/harness/bin/prod-read`); a data write
  goes through `cdv-prod` Step 3 (`.claude/harness/bin/prod-write`): one question per mutation,
  guarded by the old value, the row printed before and after, a dry run first, the `[PRODUCTION]`
  question with what changes and the dry run's numbers, then the same snippet applied once.
- After each manual production step, record it as one comment on the card through `cdv-notion-ticket` (what ran, when, by whom, the result), and write no line in the body.
- With the developer away, stop at the first step: production steps are never unattended.

## Step 3 - Report

One line per step: done, done by the developer, waiting (until when), or skipped (why), and the
card's status after the last move. A step left waiting is the first thing the next session asks
about.

## Step 4 - The run's worktree

- After the merge, offer the cleanup of the run's own worktree: `harness worktrees --repo <main checkout> --worktree <the run's worktree>` lists it when its branch is merged into the default branch and its tree is clean, with its size, its age, its run folders and its QA containers.
- On the developer's yes, run the same command with `--remove` from the main checkout, as the last step of the run, giving that yes on its input (`printf 'yes\n' | harness worktrees ... --remove`): it removes the worktree with its run folder and its QA containers, and the branch stays.
- A worktree the command does not list (a dirty tree, a branch not merged) stays; say why.
- While the developer is away the offer waits: it goes into the list they get when they are back.

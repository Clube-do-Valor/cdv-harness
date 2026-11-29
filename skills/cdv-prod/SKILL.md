---
name: cdv-prod
description: >
  Answer a question about production the safe way - registry data from the local copy first,
  production itself only for run history, the state after a deploy and the environment, always
  through `.claude/harness/bin/prod-read` (one SSH hop into the application container on a
  read-only session, rows capped, every call logged); and a production write, when one is needed,
  only through `.claude/harness/bin/prod-write` (a dry run in a transaction rolled back, one
  PRODUCTION question with what changes and the numbers, the same snippet applied once and checked
  against the dry run, the result on the card, never unattended). Triggers on "olha em produção", "check production",
  "confere no banco de prod", "o job rodou hoje?", "subiu a migration?", "what does prod say", a
  production step of cdv-rollout, or a production read inside cdv-debug. Do NOT use for local data
  questions the local copy answers, for a deploy (never), or for a smoke test that writes
  (production-affecting paths are the developer's).
metadata:
  version: 0.1.0
  owner: augusto-henriques
---

# Production

Production is read through one script and written only through another. "Read only" does not
rest on care: the script opens a read-only session before the probe, caps the rows and logs the
call, and the `prod-ssh` hook refuses any other SSH to a production host.

## Step 0 - Load the profile and the extension

1. Read `.claude/harness/profile.yaml` and, when present, `.claude/harness/profile.local.yaml` (its
   keys win). Stop when `profile.yaml` is missing: this skill runs only inside a consumer
   repository.
2. Read `<profile.extension_dir>/cdv-prod.md` when it exists (which tables hold what, the local
   copy and how fresh it is, the traps). The extension only adds or restricts; where it and this
   skill differ, the extension wins for this repository.
3. Read [production-safety.md](../../harness/references/production-safety.md).

Below, `profile.<key>` is a value from the profile. A key that is missing or `none` means the
repository does not have that thing: skip the step that needs it. With `profile.prod_ssh_target`
`none`, production is not read from this repository: answer from the local copy and say so.

## Step 1 - Where the answer is

Answer a question about registry data (a record, its fields, who changed it, counts) from the local copy first: the local database holds a production dump, so check its freshness (the newest `updated_at` of the table, or the dump's date the extension names) and say how old the answer is.

Read production only for run history (jobs, scheduled runs, failed jobs), state after a deploy (migrations, the running version) and environment (configuration, the log), or when the local copy is older than the question allows - and say why in one line before the read.

## Step 2 - Read through `prod-read`

Every production read is one call of `.claude/harness/bin/prod-read` from the repository root:

| Call | Reads | Exit |
| --- | --- | --- |
| `prod-read --probe <file>` | a PHP probe for the application's REPL | `0` read, `2` a key missing (no connection), `3` a read the script does not do, `4` SSH failed or timed out |
| `prod-read --migrate-status` | the migration status | same |
| `prod-read --failed-jobs` | the failed queue jobs | same |
| `prod-read --job-runs <name>` | the recorded runs of the jobs whose name holds `<name>` (`profile.prod_job_runs_table`) | same |
| `prod-read --logs <pattern>` | the log lines that hold `<pattern>`, newest first | same |

- The script connects to `profile.prod_ssh_target`, enters `profile.prod_app_container` as
  `profile.prod_exec_user`, sets `profile.prod_readonly_connection` when the repository has one,
  runs `profile.prod_session_readonly_sql` (default `SET SESSION TRANSACTION READ ONLY`) and then
  the probe; it prints at most `profile.prod_row_cap` lines, stops after
  `profile.prod_timeout_seconds` and appends one line per call to `profile.prod_log`.
- Write the probe in the work folder (never committed): no `<?php`, no `use` lines (full class
  names), one `echo` per row with only the columns the question needs.
- Never print a secret or a token: print its length, or `set` / `empty`. Personal data stays in
  the output only when the question needs it, and never goes into a committed file.
- Never `ssh` to a host of `profile.prod_hosts` any other way, and never retry a refused read in
  another shape: a read the script does not do (exit `3`) is a question for the developer.

## Step 3 - A production write through `prod-write`

A production write is one question per mutation, labelled as production (`[PRODUCTION]` at the start of the question), with the statement, the row it changes and what else it triggers in the question. It runs only through `.claude/harness/bin/prod-write`, from the repository root, with the same profile keys and the same SSH hop as `prod-read`: a dry run first, always, then the PRODUCTION question, then the same snippet for real.

1. Write the snippet in the work folder, like a probe (no `<?php`, no `use` lines). Guard the statement by the old value: the `where` holds the key and the value read just before (`->where('id', 42)->where('status', 'draft')`), so a row that changed since the read is not touched.
2. Print the row before and after the change inside the same snippet (`dump($before)`, the update, `dump($after)`), and report each number the change must hit with `prod_write_number('<name>', <integer>)`: the rows updated, deleted or created.
3. Write so that a dry run sends nothing out of production. Write with the query builder (`DB::table('invoices')->where(...)->update([...])`) on the default connection: an Eloquent write (`->update(`, `->save(`, `::create(`, `->delete(`) fires the model's events and observers, which mail, notify, broadcast and dispatch jobs that a rollback does not undo, so `prod-write` refuses it (exit `3`) unless it is `saveQuietly`/`updateQuietly`/`deleteQuietly` or runs inside `Model::withoutEvents(...)`. Never write through another connection (`DB::connection(...)`, `Model::on(...)`, a model that sets its own connection): the transaction covers the default connection only, and a name the script can see is refused. A snippet with effects outside the database (HTTP, queue dispatch, broadcast, mail, notification, files or cache) needs a dry mode of its own: its code reads `$prod_write_dry_run` and skips that call while it is true (a mention in a comment or a string does not count, and the snippet never assigns the variable). Without one, `prod-write` refuses it (exit `3`), and the step goes to the developer.
4. Run `prod-write --dry-run <snippet> --folder <work folder>`: it runs the snippet inside a transaction that is rolled back, prints the output and the numbers, and records the approval file (`<work folder>/prod-write/<sha256 of the snippet>.json`).
5. Ask the PRODUCTION question: `[PRODUCTION]` at its start, then what changes (the statement, the rows with their old and new values, what else it triggers) and the numbers of the dry run, with two options: run it now, or do not run it.
6. On a yes, run `prod-write --apply <snippet> --folder <work folder>` with the same snippet file: it runs once, inside a transaction, and commits only when its numbers equal the dry run's; it prints both. Exit `0` is committed. Exit `4` means the result differed from the dry run, or the snippet failed: it was rolled back, nothing changed, and you tell the developer with both numbers. Exit `3` means refused and nothing ran: a snippet changed since its dry run (one byte is enough), no dry run, an approval already used (one approval, one apply), or the developer away.
7. Record the write as one comment on the card through `cdv-notion-ticket` (what ran, when, who approved it, the dry run's numbers and the result's numbers, committed or rolled back, the old and the new value), never as a line in its body.

Never run a production write in an unattended mode (`plan-then-build` or `autonomous` with the developer away): stop at the question and wait. `prod-write` itself runs nothing while `harness away` is on. One answer covers one mutation; the next one is asked again, with its own dry run. Never write production any other way: no `ssh`, no hand-made transaction, no retry of a refused snippet in another shape.

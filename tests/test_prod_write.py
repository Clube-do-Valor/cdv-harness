"""Production is written through one script: bin/prod-write against a fake `ssh` on PATH (never a
real host), its approval file (door 5), the away flag, and the cdv-prod skill's write protocol (S6).

The fake `ssh` stands in for `php artisan tinker` inside the container. With `php` on the machine it
runs the text the script sends through PHP, over a stub `DB` facade that logs each call
(`beginTransaction`, `update`, `commit`, `rollBack`) to a file and answers `update` with
$FAKE_DB_ROWS rows, so a test sees what really ran, committed or rolled back. Without `php`, it
answers the way that text would (the numbers and the closing line), and the tests still read the
text sent."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone

from helpers import REPO_ROOT, HarnessTestCase
from test_kickoff_profile import sentences

PROD_WRITE = REPO_ROOT / "bin" / "prod-write"
SKILL = REPO_ROOT / "skills" / "cdv-prod" / "SKILL.md"
PHP = shutil.which("php")
DOOR_7 = "docker exec -i -e HOME=/tmp -u www-data $(docker ps -qf name=acme_app) sh -c 'php artisan tinker --execute \"$(cat)\"'"

PROFILE = {
    "prod_ssh_target": "prod.example.invalid",
    "prod_app_container": "acme_app",
    "prod_exec_user": "www-data",
    "prod_row_cap": "50",
    "prod_timeout_seconds": "20",
}

STUB_DB = r"""<?php
class DB {
    public static function __callStatic($name, $args) {
        file_put_contents(getenv('FAKE_DB_EVENTS'), $name . PHP_EOL, FILE_APPEND);
        return $name === 'update' ? (int) getenv('FAKE_DB_ROWS') : null;
    }
}
"""

FAKE_SSH = """#!{python}
import json, os, re, subprocess, sys, tempfile
text = sys.stdin.read()
with open(os.environ["FAKE_SSH_CALLS"], "a") as log:
    log.write(json.dumps({{"argv": sys.argv[1:], "stdin": text}}) + "\\n")
php = os.environ.get("FAKE_SSH_PHP")
if php:
    with tempfile.NamedTemporaryFile("w", suffix=".php", delete=False) as handle:
        handle.write({stub!r} + text)
    proc = subprocess.run([php, "-d", "display_errors=stderr", handle.name], capture_output=True, text=True)
    os.unlink(handle.name)
    sys.stdout.write(proc.stdout)
    sys.stderr.write(proc.stderr)
    sys.exit(proc.returncode)
# No php: answer as the text would, for the test snippets below (one update, one number).
nonce = re.search(r"PROD-WRITE ([0-9a-f]+) END", text).group(1)
rows = int(os.environ.get("FAKE_DB_ROWS", "0"))
events = ["beginTransaction", "update"]
out = "changed: %d\\n" % rows
numbers = {{}}
if "prod_write_number('invoices_paid'" in text.split("DB::beginTransaction();", 1)[1]:
    numbers = {{"invoices_paid": rows}}
    out += "NUMBER invoices_paid=%d\\n" % rows
expected = re.search(r"json_decode\\('(.*?)', true\\)", text)
if expected is None:
    events.append("rollBack")
    out += "PROD-WRITE %s END ok rolled-back\\n" % nonce
elif json.loads(expected.group(1)) == numbers:
    events.append("commit")
    out += "PROD-WRITE %s END ok committed\\n" % nonce
else:
    events.append("rollBack")
    out += "PROD-WRITE %s END differs rolled-back\\n" % nonce
with open(os.environ["FAKE_DB_EVENTS"], "a") as log:
    log.write("".join(e + "\\n" for e in events))
sys.stdout.write(out)
"""

# The write the tests approve: one guarded update, the row count reported as a number.
SNIPPET = (
    "$changed = DB::update(\"update invoices set status = 'paid' where id = 42 and status = 'draft'\");\n"
    "echo 'changed: ', $changed, PHP_EOL;\n"
    "prod_write_number('invoices_paid', $changed);\n"
)
GUARDED = "if (! $prod_write_dry_run) {{ {call} }}\n"
OUTSIDE = {
    "HTTP": "Http::post('https://hooks.example.invalid/invoices', ['id' => 42]);",
    "queue dispatch": "App\\Jobs\\SyncInvoice::dispatch(42);",
    "mail": "Mail::to($user)->send(new App\\Mail\\InvoicePaid(42));",
    "notification": "App\\Models\\User::find(7)->notify(new App\\Notifications\\InvoicePaid(42));",
}


def iso_z(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ProdWriteCase(HarnessTestCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "repo"
        (self.root / ".claude" / "harness").mkdir(parents=True)
        self.state = self.tmp / "state"
        self.env["XDG_STATE_HOME"] = str(self.state)
        self.folder = self.tmp / "work"
        self.folder.mkdir()
        self.calls = self.tmp / "ssh-calls.jsonl"
        self.events = self.tmp / "db-events.txt"
        self.log = self.tmp / "prod.log"
        ssh = self.bin_dir / "ssh"
        ssh.write_text(FAKE_SSH.format(python=sys.executable, stub=STUB_DB))
        ssh.chmod(0o755)
        self.snippet = self.folder / "fix.php"
        self.snippet.write_text(SNIPPET)
        self.profile()

    def profile(self, **changes):
        values = dict(PROFILE, prod_log=str(self.log))
        values.update(changes)
        text = "".join(f"{key}: {value}\n" for key, value in values.items() if value is not None)
        (self.root / ".claude" / "harness" / "profile.yaml").write_text(text)

    def write(self, *args, rows=1, folder=True):
        env = dict(
            self.env,
            PATH=f"{self.bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
            FAKE_SSH_CALLS=str(self.calls),
            FAKE_DB_EVENTS=str(self.events),
            FAKE_DB_ROWS=str(rows),
        )
        if PHP:
            env["FAKE_SSH_PHP"] = PHP
        extra = ["--folder", str(self.folder)] if folder else []
        return subprocess.run(
            [sys.executable, str(PROD_WRITE), "--root", str(self.root), *[str(a) for a in args], *extra],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )

    def ok(self, *args, **kwargs):
        proc = self.write(*args, **kwargs)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc

    def ssh_calls(self):
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines() if line.strip()]

    def db_events(self):
        events = self.events.read_text().split() if self.events.exists() else []
        self.events.unlink(missing_ok=True)
        return events

    def sha(self, path=None):
        return hashlib.sha256((path or self.snippet).read_bytes()).hexdigest()

    def approval(self, path=None, folder=None):
        return (folder or self.folder) / "prod-write" / f"{self.sha(path)}.json"

    def set_away(self, text):
        flag = self.state / "cdv-harness" / "away"
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(text, encoding="utf-8")
        return flag


class ProdWriteTest(ProdWriteCase):
    def test_dry_run_rolls_back_and_records_the_approval(self):
        proc = self.ok("--dry-run", self.snippet)

        # One call through the same hop as prod-read, the snippet inside a transaction rolled back.
        [call] = self.ssh_calls()
        self.assertEqual(call["argv"], ["prod.example.invalid", DOOR_7])
        text = call["stdin"]
        begin, body, rollback = text.index("DB::beginTransaction();"), text.index(SNIPPET.strip()), text.index("DB::rollBack();")
        self.assertLess(begin, body)
        self.assertLess(body, rollback)
        self.assertNotIn("DB::commit", text)
        self.assertNotIn("READ ONLY", text)
        self.assertEqual(self.db_events(), ["beginTransaction", "update", "rollBack"])

        # The approval file: door 5, exactly its four keys.
        record = json.loads(self.approval().read_text())
        self.assertEqual(sorted(record), ["approved_at", "dry_run_output", "numbers", "sha256"])
        self.assertEqual(record["sha256"], self.sha())
        self.assertEqual(record["numbers"], {"invoices_paid": 1})
        self.assertIn("changed: 1", record["dry_run_output"])
        self.assertNotIn("PROD-WRITE", record["dry_run_output"])
        stamp = datetime.strptime(record["approved_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        self.assertLess(abs((datetime.now(timezone.utc) - stamp).total_seconds()), 300)
        self.assertRegex(proc.stdout, r"invoices_paid\s*=\s*1")
        self.assertIn(self.sha(), proc.stdout)
        self.assertIn("rolled back", proc.stdout)

        # With no work folder, the approval goes to the machine's state folder.
        self.ok("--dry-run", self.snippet, folder=False)
        self.assertTrue(self.approval(folder=self.state / "cdv-harness").is_file())

        # A dry run that reports no number gives nothing to check the real run against: exit 3, no approval.
        quiet = self.folder / "quiet.php"
        quiet.write_text(SNIPPET.replace("prod_write_number('invoices_paid', $changed);\n", ""))
        proc = self.write("--dry-run", quiet)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("prod_write_number", proc.stderr)
        self.assertFalse(self.approval(quiet).exists())

        # Every call leaves one log line: time, mode, sha256 of the snippet, exit code.
        lines = self.log.read_text().splitlines()
        self.assertEqual(len(lines), 3, lines)
        self.assertRegex(lines[0], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z mode=dry-run sha256=" + self.sha() + r" exit=0$")

    def test_apply_refuses_a_changed_or_unapproved_snippet_with_exit_3(self):
        # No approval file at all: exit 3, nothing runs.
        proc = self.write("--apply", self.snippet)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("--dry-run", proc.stderr)
        self.assertEqual(self.ssh_calls(), [])

        self.ok("--dry-run", self.snippet)
        self.db_events()
        approved = self.snippet.read_bytes()

        # One byte changed since the dry run: exit 3, nothing runs, the approval stays.
        self.snippet.write_bytes(approved.replace(b"id = 42", b"id = 43"))
        proc = self.write("--apply", self.snippet)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn(hashlib.sha256(approved).hexdigest(), proc.stderr)
        self.assertEqual(len(self.ssh_calls()), 1)
        self.assertEqual(self.db_events(), [])
        self.snippet.write_bytes(approved)
        self.assertTrue(self.approval().is_file())

        # The same file: it runs, inside a transaction that commits when the numbers match.
        proc = self.ok("--apply", self.snippet)
        calls = self.ssh_calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["argv"], ["prod.example.invalid", DOOR_7])
        self.assertIn(SNIPPET.strip(), calls[1]["stdin"])
        self.assertEqual(self.db_events(), ["beginTransaction", "update", "commit"])
        self.assertIn("committed", proc.stdout)

    def test_apply_mismatch_with_the_dry_run_exits_4_and_rolls_back(self):
        self.ok("--dry-run", self.snippet, rows=1)
        self.db_events()

        # The real run changes 2 rows where the dry run changed 1: rolled back, not committed, exit 4.
        proc = self.write("--apply", self.snippet, rows=2)
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertEqual(self.db_events(), ["beginTransaction", "update", "rollBack"])
        self.assertRegex(proc.stdout, r"dry run:.*invoices_paid\s*=\s*1")
        self.assertRegex(proc.stdout, r"this run:.*invoices_paid\s*=\s*2")
        self.assertIn("rolled back", proc.stdout + proc.stderr)
        self.assertNotRegex(proc.stdout, r"\bcommitted\b")

        # The text sent decides on the host, before the commit: the dry run's numbers ride along and
        # `DB::commit()` is reached only when the numbers match.
        text = self.ssh_calls()[-1]["stdin"]
        self.assertIn(json.dumps({"invoices_paid": 1}), text)
        self.assertLess(text.index(SNIPPET.strip()), text.index("DB::commit();"))
        self.assertLess(text.index("=== $prod_write_expected"), text.index("DB::commit();"))

        # A match prints both numbers too, and commits.
        self.ok("--dry-run", self.snippet, rows=3)
        self.db_events()
        proc = self.ok("--apply", self.snippet, rows=3)
        self.assertRegex(proc.stdout, r"dry run:.*invoices_paid\s*=\s*3")
        self.assertRegex(proc.stdout, r"this run:.*invoices_paid\s*=\s*3")
        self.assertEqual(self.db_events(), ["beginTransaction", "update", "commit"])

    def test_snippet_with_outside_effects_exits_3(self):
        for kind, call in OUTSIDE.items():
            for mode in ("--dry-run", "--apply"):
                with self.subTest(kind=kind, mode=mode):
                    snippet = self.folder / "outside.php"
                    snippet.write_text(call + "\n" + SNIPPET)
                    proc = self.write(mode, snippet)
                    self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
                    self.assertIn(kind, proc.stderr)
                    self.assertIn("$prod_write_dry_run", proc.stderr)
                    self.assertEqual(self.ssh_calls(), [])
                    self.assertFalse(self.approval(snippet).exists())

        # A dry mode of its own: the outside call is skipped while `$prod_write_dry_run` is true.
        for kind, call in OUTSIDE.items():
            with self.subTest(kind=kind, dry_mode=True):
                snippet = self.folder / "guarded.php"
                snippet.write_text(GUARDED.format(call=call) + SNIPPET)
                self.ok("--dry-run", snippet)
                self.assertTrue(self.approval(snippet).is_file())
                self.assertIn("$prod_write_dry_run = true;", self.ssh_calls()[-1]["stdin"])

        # What a dry run cannot roll back is refused too: transaction control, a schema change, exit.
        for line in ("DB::commit();", "DB::statement('ALTER TABLE invoices ADD paid_at datetime');",
                     "Schema::drop('invoices');", "exit(0);"):
            with self.subTest(line=line):
                snippet = self.folder / "unsafe.php"
                snippet.write_text(SNIPPET + line + "\n")
                proc = self.write("--dry-run", snippet)
                self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
                self.assertEqual(len(self.ssh_calls()), len(OUTSIDE))

        # A broadcast leaves the system like a queued job does.
        calls_before = len(self.ssh_calls())
        for line in ("broadcast(new App\\Events\\InvoicePaid(42));",
                     "Broadcast::event(new App\\Events\\InvoicePaid(42));",
                     "$event->broadcast(new App\\Events\\InvoicePaid(42));"):
            with self.subTest(broadcast=line):
                snippet = self.folder / "broadcast.php"
                snippet.write_text(line + "\n" + SNIPPET)
                proc = self.write("--dry-run", snippet)
                self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
                self.assertIn("queue dispatch", proc.stderr)

        # An Eloquent write fires the model's events and observers (mail, jobs, notifications):
        # refused, whatever the call - an instance write, a static create, a delete.
        for line in ("App\\Models\\Invoice::find(42)->update(['status' => 'paid']);",
                     "$invoice->save();",
                     "App\\Models\\Payment::create(['invoice_id' => 42]);",
                     "$invoice->delete();",
                     "App\\Models\\Invoice::where('id', 42)->update(['status' => 'paid']);",
                     "$rows = DB::table('invoices')->where('id', 42)->update(['status' => Payment::create([])]);"):
            with self.subTest(model_write=line):
                snippet = self.folder / "model.php"
                snippet.write_text(line + "\n" + SNIPPET)
                proc = self.write("--dry-run", snippet)
                self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
                self.assertIn("Eloquent", proc.stderr)
                self.assertFalse(self.approval(snippet).exists())
        # ... unless it is a query-builder statement, quiet, under `withoutEvents`, or has its own dry mode:
        # not refused (it reaches the host; the stub app has no `$invoice`, so the run itself may fail).
        for line in ("$n = DB::table('invoices')->where('id', 42)->update(['status' => 'paid']);",
                     "$invoice->saveQuietly();",
                     "$invoice->updateQuietly(['status' => 'paid']);",
                     "App\\Models\\Invoice::withoutEvents(function () use ($invoice) { $invoice->update(['status' => 'paid']); });",
                     "if (! $prod_write_dry_run) { $invoice->update(['status' => 'paid']); }"):
            with self.subTest(allowed=line):
                snippet = self.folder / "quiet-model.php"
                snippet.write_text(line + "\n" + SNIPPET)
                self.assertNotEqual(self.write("--dry-run", snippet).returncode, 3)
        self.assertEqual(len(self.ssh_calls()), calls_before + 5)

        # The transaction covers the default connection only: another one is refused, as a name
        # the script can see (`DB::connection(`, `Model::on(`, `setConnection(`).
        calls_before = len(self.ssh_calls())
        for line in ("DB::connection('warehouse')->table('t')->where('id', 1)->update(['a' => 1]);",
                     "App\\Models\\Invoice::on('warehouse')->where('id', 1)->get();",
                     "$invoice->setConnection('warehouse');"):
            with self.subTest(connection=line):
                snippet = self.folder / "connection.php"
                snippet.write_text(line + "\n" + SNIPPET)
                proc = self.write("--dry-run", snippet)
                self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
                self.assertIn("connection", proc.stderr)
        self.assertEqual(len(self.ssh_calls()), calls_before)

        # `$prod_write_dry_run` counts only when the code reads it: not in a comment, not in a string,
        # and never assigned.
        for text in ("// no $prod_write_dry_run needed\n" + OUTSIDE["HTTP"],
                     "/* $prod_write_dry_run */ " + OUTSIDE["HTTP"],
                     "# $prod_write_dry_run\n" + OUTSIDE["queue dispatch"],
                     "$note = 'reads $prod_write_dry_run';\n" + OUTSIDE["mail"]):
            with self.subTest(flag_not_read=text):
                snippet = self.folder / "comment.php"
                snippet.write_text(text + "\n" + SNIPPET)
                proc = self.write("--dry-run", snippet)
                self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
                self.assertIn("outside the database", proc.stderr)
        snippet = self.folder / "assigned.php"
        snippet.write_text("$prod_write_dry_run = false;\n" + OUTSIDE["HTTP"] + "\n" + SNIPPET)
        proc = self.write("--dry-run", snippet)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("assigns", proc.stderr)
        self.assertEqual(len(self.ssh_calls()), calls_before)

    def test_an_approval_allows_exactly_one_apply(self):
        self.ok("--dry-run", self.snippet)
        self.ok("--apply", self.snippet)
        self.assertEqual(len(self.ssh_calls()), 2)
        self.assertFalse(self.approval().exists())

        proc = self.write("--apply", self.snippet)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(len(self.ssh_calls()), 2)

        # An apply that ended in a mismatch used its approval too.
        self.ok("--dry-run", self.snippet, rows=1)
        self.assertEqual(self.write("--apply", self.snippet, rows=2).returncode, 4)
        proc = self.write("--apply", self.snippet, rows=1)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(len(self.ssh_calls()), 4)

        # The used approval is kept beside the folder's approvals, with the run's result.
        used = sorted((self.folder / "prod-write" / "applied").glob(f"{self.sha()}*.json"))
        self.assertEqual(len(used), 2)
        results = [json.loads(path.read_text()) for path in used]
        self.assertEqual(sorted(r["result"] for r in results), ["committed", "rolled back"])

    def test_apply_while_away_exits_3(self):
        self.ok("--dry-run", self.snippet)
        self.db_events()

        later = iso_z(datetime.now(timezone.utc) + timedelta(hours=8)) + "\n"
        for flag in (later, "not a time\n"):
            with self.subTest(flag=flag.strip()):
                self.set_away(flag)
                proc = self.write("--apply", self.snippet)
                self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
                self.assertIn("away", proc.stderr)
                self.assertEqual(len(self.ssh_calls()), 1)
                self.assertEqual(self.db_events(), [])
                self.assertTrue(self.approval().is_file())
                # Nothing runs while away: not a dry run either.
                self.assertEqual(self.write("--dry-run", self.snippet).returncode, 3)
                self.assertEqual(len(self.ssh_calls()), 1)

        # The flag's time passed: the approval is still there and runs.
        self.set_away(iso_z(datetime.now(timezone.utc) - timedelta(hours=1)) + "\n")
        self.ok("--apply", self.snippet)
        self.assertEqual(self.db_events(), ["beginTransaction", "update", "commit"])

    def test_missing_key_exits_2_and_another_mode_exits_3_without_connecting(self):
        for key in ("prod_ssh_target", "prod_log"):
            with self.subTest(missing=key):
                self.profile(**{key: "none"})
                proc = self.write("--dry-run", self.snippet)
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn(key, proc.stderr)
        self.profile()
        for args in (["--run", self.snippet], ["--dry-run"], ["--dry-run", self.snippet, "--apply", self.snippet]):
            with self.subTest(args=args):
                self.assertIn(self.write(*args).returncode, (2, 3))
        self.assertEqual(self.ssh_calls(), [])

    def test_prod_log_comes_from_the_machine_file_under_the_local_profile(self):
        # Plan S1, criteria 1 and 6: profile.yaml < machine.yaml < profile.local.yaml.
        config = self.tmp / "config"
        self.env["XDG_CONFIG_HOME"] = str(config)
        machine = config / "cdv-harness" / "machine.yaml"
        machine.parent.mkdir(parents=True)
        machine_log, local_log = self.tmp / "machine.log", self.tmp / "local.log"
        self.profile(prod_log="none")
        machine.write_text(f"prod_log: {machine_log}\n")
        self.ok("--dry-run", self.snippet)
        self.assertEqual(len(machine_log.read_text().splitlines()), 1)
        (self.root / ".claude" / "harness" / "profile.local.yaml").write_text(f"prod_log: {local_log}\n")
        self.ok("--dry-run", self.snippet)
        self.assertEqual(len(local_log.read_text().splitlines()), 1)
        self.assertEqual(len(machine_log.read_text().splitlines()), 1)
        # A machine file that is not flat YAML is named and left out: the repository's `none` holds.
        (self.root / ".claude" / "harness" / "profile.local.yaml").unlink()
        machine.write_text(f"prod_log:\n  nested: {machine_log}\n")
        proc = self.write("--dry-run", self.snippet)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn(f"{machine}:2:", proc.stderr)
        self.assertIn("prod_log", proc.stderr)

    def test_executable(self):
        self.assertTrue(os.access(PROD_WRITE, os.X_OK))


class ProdWriteSkillTest(unittest.TestCase):
    def assertSentence(self, *patterns):
        regexes = [re.compile(p, re.I) for p in patterns]
        found = [s for s in sentences(SKILL.read_text(encoding="utf-8")) if all(r.search(s) for r in regexes)]
        self.assertTrue(found, f"no sentence of cdv-prod/SKILL.md holds all of {patterns}")
        return found

    def test_cdv_prod_describes_the_production_dialog_and_the_card_record(self):
        text = SKILL.read_text(encoding="utf-8")
        # The dry run first, through the script.
        self.assertSentence(r"prod-write --dry-run", r"transaction", r"rolled back", r"approval")
        # The PRODUCTION dialog: what changes and the numbers of the dry run.
        self.assertSentence(r"\[PRODUCTION\]", r"what changes", r"numbers", r"dry run")
        # On a yes, the same snippet runs for real and is checked against the dry run.
        self.assertSentence(r"prod-write --apply", r"same snippet", r"(numbers|dry run)")
        self.assertSentence(r"exit .?4", r"rolled back")
        # The result recorded on the card.
        self.assertSentence(r"Record the write as one comment on the card", r"`cdv-notion-ticket`",
                            r"numbers", r"committed or rolled back")
        # How to write a snippet whose dry run sends nothing out: the query builder, no model events,
        # the default connection, and a dry mode that reads the variable.
        self.assertSentence(r"Eloquent", r"events", r"refuses", r"saveQuietly", r"withoutEvents")
        self.assertSentence(r"never write through another connection", r"default connection")
        self.assertSentence(r"reads `\$prod_write_dry_run`", r"comment or a string does not count")
        # The old instruction that the developer runs the snippet by hand is gone.
        self.assertNotRegex(text, r"`prod-read` cannot write")


if __name__ == "__main__":
    unittest.main()

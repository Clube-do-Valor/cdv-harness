"""The card contract checker (skills/cdv-notion-ticket/scripts/card_contract.py) against synthetic cards.

The checker and the cdv-notion client are loaded as modules; the client's transport is a fake Notion
(card_fixtures.CardNotion) and HOME is a temporary directory, so nothing reaches Notion."""

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import card_fixtures as cf
from card_fixtures import ANA, BRUNO, ME, NOBODY_KNOWN, TOKEN, uid
from helpers import REPO_ROOT
from test_notion import child_page

REFERENCE = REPO_ROOT / "skills" / "cdv-notion-ticket" / "references" / "card-contract.md"

# Door 1 of the plan, as the plan writes it (blank lines are not part of the contract).
DOOR_1 = {
    "task": """## Pedido
<the request as it arrived, in the words of who asked; never rewritten>

## Entrega
**Objetivo:** <one sentence>
**Pronto quando:**
- <1 to 5 criteria someone can observe>
**Fora desta entrega:** <what does not enter, and where it goes>
**Onde:** <repository>, <repository>
**Plano:** <mention of the child page>
**PRs:** <repository> #<n> · <repository> #<n>

## Fechamento
- <what changed for who asked>
- Fora do código: <what was done or is pending outside the code>
""",
    "form-closing": """## Fechamento
- <what changed for who asked>
- Fora do código: <what was done or is pending outside the code>
PR: #<n>
""",
    "project": """### 🎯 Objetivo
<one paragraph, present tense>
### ✅ O que será feito
- <...>
### 🚫 O que NÃO será feito
- <...>
### 🔗 Dependências
- <...>
### 🔎 Decisões
<pointer to the decisions and, per slice, to the task that holds its plan>
### 🧾 Mudanças de escopo
- **<dd/mm>** · Entrou: <...>. Saiu: <...>. <who decided, or where it came from>. CES de <x> para <y>.
""",
}
DOOR_1["task-small"] = "\n".join(l for l in DOOR_1["task"].splitlines() if not l.startswith("**Plano:**")) + "\n"

# The task skeletons of the layout before `since`: no command prints them, and their placeholders
# are still placeholders on a card of that layout.
OLD_SKELETONS = {kind: entry["text"] for kind, entry in cf.contract()["old_skeletons"].items()}

# Door 5 of the usage review release: the layout a person reads.
DOOR_5 = """## Resumo
**Problema:** <what the thing is, what was wrong, who it affected and how it was found, in plain words; only what the request, its comments and the code say>
**O que muda:**
- <1 to 3 items: what changes for who asked; at the closing, what changed and what was done outside the code>
**Telas:** <the screenshots of the QA, each with its step as caption>
<toggle>
Para o agente
## Pedido
<the request as it arrived, in the words of who asked; never rewritten>
## Entrega
**Pronto quando:**
- <1 to 5 criteria someone can observe>
**Fora desta entrega:** <what does not enter, and where it goes>
**Onde:** <repository>, <repository>
**Plano:** <mention of the child page, one per repository>
**PRs:** <repository> #<n> · <repository> #<n>
</toggle>
"""

REQUEST = "## Pedido\n\nA equipe de cobrança quer baixar as faturas do mês numa planilha.\n\n"


def entrega(items=3, objective="Exportar as faturas do mês numa planilha.", prs="billing-api #12"):
    lines = ["## Entrega", "", f"**Objetivo:** {objective}", "", "**Pronto quando:**", ""]
    lines += [f"- Critério observável {i}." for i in range(1, items + 1)]
    lines += ["", "**Fora desta entrega:** notas fiscais.", "", "**Onde:** billing-api", ""]
    if prs is not None:
        lines += [f"**PRs:** {prs}", ""]
    return "\n".join(lines) + "\n"


def fechamento(items=2):
    lines = ["## Fechamento", ""] + [f"- Mudou a coisa {i} para quem pediu." for i in range(1, items + 1)]
    return "\n".join(lines) + "\n"


def full_task(items=3, closing=2, prs="billing-api #12"):
    return REQUEST + entrega(items, prs=prs) + "\n" + (fechamento(closing) if closing else "")


def nonblank(text):
    return [line for line in text.splitlines() if line.strip()]


PR_URL = "https://example.com/acme/billing-api/pull/12"
SUMMARY = "A equipe de cobrança baixa as faturas do mês numa planilha."


class CardCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="card-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home), "NOTION_API_TOKEN": TOKEN})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.n = cf.real_client()
        self.fake = cf.CardNotion()
        self.n.TRANSPORT = self.fake
        self.n.SLEEP = lambda seconds: None
        self.cc = cf.load_checker(self.n)
        self.settings({"me": ME, "card": {"old_layout_since": cf.SINCE}})

    def settings(self, value):
        path = self.home / ".config" / "cdv-notion" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")

    def add(self, built):
        page, body = built
        self.fake.add(page, body)
        return page["id"]

    def check(self, ref, *flags):
        return cf.run_main(self.cc, ["check", ref, *flags])

    def rules(self, ref, *flags):
        code, out, err = self.check(ref, "--json", *flags)
        self.assertIn(code, (0, 1), err)
        found = json.loads(out)
        self.assertEqual(code, 1 if found else 0)
        return [f["rule"] for f in found]

    def assertClean(self, ref, *flags):
        code, out, err = self.check(ref, *flags)
        self.assertEqual((code, out), (0, ""), err)

    def set_body(self, page_id, body):
        self.fake.markdown[page_id] = body


class SkeletonTest(CardCase):
    def test_skeleton_prints_each_kind_as_door_1(self):
        reference = REFERENCE.read_text(encoding="utf-8")
        for kind in ("form-closing", "project"):
            with self.subTest(kind=kind):
                code, out, err = cf.run_main(self.cc, ["skeleton", kind])
                self.assertEqual(code, 0, err)
                self.assertEqual(nonblank(out), nonblank(DOOR_1[kind]))
                self.assertIn(out.strip(), reference)
        for kind in ("task", "task-small"):  # the layout before `since` is kept for its placeholders only
            self.assertEqual(nonblank(OLD_SKELETONS[kind]), nonblank(DOOR_1[kind]))

    def test_the_task_skeleton_opens_on_resumo_and_folds_the_request_and_the_delivery(self):
        reference = REFERENCE.read_text(encoding="utf-8")
        code, out, err = cf.run_main(self.cc, ["skeleton", "task"])
        self.assertEqual(code, 0, err)
        self.assertEqual(nonblank(out), nonblank(DOOR_5))
        self.assertIn(out.strip(), reference)
        lines = nonblank(out)
        self.assertEqual(lines[0], "## Resumo")
        opened, closed = lines.index("<toggle>"), lines.index("</toggle>")
        self.assertEqual(lines[opened + 1], "Para o agente")
        self.assertEqual(closed, len(lines) - 1)
        reader = [line.split(":**")[0] + ":**" for line in lines[:opened] if line.startswith("**")]
        self.assertEqual(reader, ["**Problema:**", "**O que muda:**", "**Telas:**"])
        folded = [line.split(":**")[0] + ":**" if line.startswith("**") else line for line in lines[opened + 2:closed]
                  if line.startswith(("**", "## "))]
        self.assertEqual(folded, ["## Pedido", "## Entrega", "**Pronto quando:**", "**Fora desta entrega:**", "**Onde:**",
                                  "**Plano:**", "**PRs:**"])
        for gone in ("Objetivo", "Fechamento"):
            self.assertNotIn(gone, out)
        small = cf.run_main(self.cc, ["skeleton", "task-small"])[1]
        self.assertEqual(nonblank(small), [line for line in nonblank(DOOR_5) if not line.startswith("**Plano:**")])
        self.assertIn(small.strip(), reference)

    def test_the_checker_runs_by_its_path_with_no_interpreter_in_front(self):
        ran = subprocess.run([str(cf.CHECKER), "skeleton", "task-small"], cwd=str(self.tmp), capture_output=True,
                             text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(nonblank(ran.stdout), [line for line in nonblank(DOOR_5) if not line.startswith("**Plano:**")])
        listed = subprocess.run(["git", "ls-files", "-s", "skills"], cwd=str(REPO_ROOT), capture_output=True, text=True,
                                check=True).stdout.splitlines()
        seen = []
        for mode, _sha, _stage, name in (line.split(maxsplit=3) for line in listed):
            # a script with an interpreter line is called by its path; tlc-spec-lean's are called through python3
            if "/scripts/" not in name or name.startswith("skills/tlc-spec-lean/"):
                continue
            if (REPO_ROOT / name).read_bytes().startswith(b"#!"):
                seen.append(name)
                self.assertEqual(mode, "100755", f"{name} is committed as {mode}")
        self.assertIn("skills/cdv-notion-ticket/scripts/card_contract.py", seen)
        for text in REPO_ROOT.glob("skills/cdv-*/**/*.md"):
            for match in re.finditer(r"(python3 )?\S*tlc-spec-lean/scripts/\w+\.py", text.read_text(encoding="utf-8")):
                self.assertTrue(match.group(1), f"{text.name} names {match.group(0)} with no python3 in front")

    def test_skeleton_of_an_unknown_kind_exits_2_naming_the_four(self):
        code, out, err = cf.run_main(self.cc, ["skeleton", "unknown"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        for kind in ("task", "task-small", "form-closing", "project"):
            self.assertIn(kind, err)

    def test_each_skeleton_filled_with_its_examples_has_no_finding(self):
        skeletons = cf.contract()["skeletons"]
        status = {"merged": "Rollout", "done": "Done"}
        for number, kind in enumerate(("task", "task-small"), start=1):
            with self.subTest(kind=kind):
                entry = skeletons[kind]
                props = entry["example_properties"]
                page = self.add(cf.task(number, entry["example"], status=status[entry["moment"]],
                                        pr=props["pull_request"], summary=props["summary"], created=cf.CREATED_NEW))
                self.assertClean(page)
                old = cf.contract()["old_skeletons"][kind]
                page = self.add(cf.task(number + 10, old["example"], status=status[old["moment"]],
                                        pr=props["pull_request"], summary=props["summary"]))
                self.assertClean(page)
        with self.subTest(kind="form-closing"):
            entry = skeletons["form-closing"]
            props = entry["example_properties"]
            body = "## Prazo\n\nAté sexta.\n\n## Impacto\n\nAlto.\n\n" + entry["example"]
            page = self.add(cf.task(3, body, status=status[entry["moment"]], email="cliente@example.com",
                                    pr=props["pull_request"], summary=props["summary"]))
            self.assertClean(page)
        with self.subTest(kind="project"):
            page = self.add(cf.project(4, cf.project_body(current=skeletons["project"]["example"])))
            self.assertClean(page)


class NamesMapTest(CardCase):
    def test_names_map_holds_the_door_4_defaults(self):
        names = self.cc.names({})
        self.assertEqual(names["tasks"]["source"], "Tasks")
        self.assertEqual(names["tasks"]["properties"], {
            "status": "Status", "summary": "Resumo", "requester": "Requester", "assignee": "Assignee",
            "pull_request": "Pull Request", "tags": "Tags", "type": "Type", "sprint": "Sprint",
            "project": "Project", "email": "Email"})
        self.assertEqual(names["tasks"]["tag"], "Helpdesk")
        self.assertEqual(names["tasks"]["types"], {"task": "Tarefa", "bug": "Bug"})
        self.assertEqual(names["status"], {
            "not_started": "Not started", "in_progress": "In progress", "pull_request_open": "Code Review",
            "merged": "Rollout", "deployed": "Rollout", "done": "Done", "archived": "Archived"})
        self.assertEqual(names["sprints"], {"source": "Sprints", "status_property": "Sprint status", "current": "Current"})
        self.assertEqual(names["projects"]["source"], "Projects")
        self.assertEqual(names["projects"]["toggles"], {
            "request": "Descrição do Projeto", "current": "Discovery & Define",
            "checklist": "Checklist de Desenvolvimento"})
        self.assertEqual(names["projects"]["properties"], {"executors": "Executores", "score": "Pontuação Total Projeto"})
        self.assertEqual((names["since"], names["old_layout_since"]), ("2026-12-07", "2026-11-25"))

    def test_card_setting_replaces_a_default_and_bad_settings_exit_2(self):
        review = self.add(cf.task(1, full_task(), status="Code Review", summary=SUMMARY))
        renamed = self.add(cf.task(2, full_task(), status="Em revisão", summary=SUMMARY))
        self.assertIn("pr-property", self.rules(review))
        self.assertEqual(self.rules(renamed), [])
        self.settings({"me": ME, "card": {"old_layout_since": cf.SINCE, "status": {"pull_request_open": "Em revisão"}}})
        self.assertIn("pr-property", self.rules(renamed))
        self.assertEqual(self.rules(review), [])
        self.settings({"card": {"status": {"reviewing": "Em revisão"}}})
        code, out, err = self.check(review)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("card.status.reviewing", err)
        self.settings("{not json")
        code, out, err = self.check(review)
        self.assertEqual((code, out), (2, ""))
        self.assertIn(str(self.home / ".config" / "cdv-notion" / "config.json"), err)


class ClassifyTest(CardCase):
    def test_a_page_outside_tasks_and_projects_is_not_a_card(self):
        task_page = self.add(cf.task(1, full_task()))
        plan = child_page(uid(0x6001), "Plano técnico: exportar faturas", task_page)
        self.fake.add(plan, "Status: Done\n\n## Entrega\n")
        wiki = cf.row(1, cf.DS_WIKI)
        self.fake.add(wiki, "Status: Done\n")
        sprint = cf.row(2, cf.DS_SPRINTS)
        self.fake.add(sprint, "Status: Done\n")
        for ref in (plan["id"], wiki["id"], sprint["id"], cf.DS_TASKS):
            with self.subTest(ref=ref):
                self.assertClean(ref)

    def test_a_card_created_before_since_is_exempt_unless_its_body_was_replaced(self):
        before = self.add(cf.task(1, "", created="2026-10-31T23:59:00.000Z"))
        on_the_day = self.add(cf.task(2, "", created="2026-11-01T00:00:00.000Z"))
        self.assertClean(before)
        self.assertEqual(self.check(before, "--body-replaced")[0], 1)
        self.assertEqual(self.check(on_the_day)[0], 1)
        # The tracked default is the day the pattern started: both cards above came before it, and a card
        # is judged from its first minute on.
        self.settings({"me": ME})
        start = json.loads(cf.CONTRACT.read_text())["names"]["old_layout_since"]
        day = datetime.date.fromisoformat(start)
        eve = (day - datetime.timedelta(days=1)).isoformat()
        before_start = self.add(cf.task(3, "", created=f"{eve}T23:59:00.000Z"))
        on_start = self.add(cf.task(4, "", created=f"{start}T00:00:00.000Z"))
        for ref in (before, on_the_day, before_start):
            with self.subTest(ref=ref):
                self.assertClean(ref)
        self.assertEqual(self.check(on_start)[0], 1)

    def test_a_card_of_someone_else_is_exempt_unless_its_body_was_replaced(self):
        other = self.add(cf.task(1, "", assignee=(BRUNO,)))
        nobody = self.add(cf.task(2, "", assignee=()))
        both = self.add(cf.task(3, "", assignee=(BRUNO, ANA)))
        unknown = self.add(cf.task(4, "", assignee=(NOBODY_KNOWN,)))
        self.assertClean(other)
        self.assertEqual(self.check(other, "--body-replaced")[0], 1)
        for ref in (nobody, both, unknown):
            with self.subTest(ref=ref):
                self.assertEqual(self.check(ref)[0], 1)
        their_project = self.add(cf.project(5, cf.project_body(request=None), executors=(BRUNO,)))
        self.assertClean(their_project)
        self.settings({"card": {"old_layout_since": cf.SINCE}})  # no `me`, and git gives no e-mail
        self.assertEqual(self.check(other)[0], 1)


class TaskRulesTest(CardCase):
    def test_not_started_archived_or_unmapped_status_owes_no_zone(self):
        for number, status in enumerate(("Not started", "Archived", "On Hold/Blocked"), start=1):
            with self.subTest(status=status):
                page = self.add(cf.task(number, "", status=status, assignee=(), requester=(), type_=None))
                self.assertClean(page)
                self.set_body(page, "Status: Done\n")
                self.assertEqual(self.rules(page), ["status-in-body"])
        page = self.add(cf.task(9, "## Pedido\n\nPrimeiro texto.\n", status="Not started"))
        self.assertClean(page)
        self.set_body(page, "## Pedido\n\nOutro texto.\n")
        self.assertEqual(self.rules(page), ["request-changed"])

    def test_an_in_progress_task_owes_request_delivery_objective_done_when_and_people(self):
        empty = self.add(cf.task(1, "Um texto solto.\n", assignee=(), requester=(), type_=None))
        self.assertEqual(sorted(self.rules(empty)),
                         sorted(["request-zone", "delivery-zone", "objective", "done-when", "people", "people", "type"]))
        complete = self.add(cf.task(2, full_task()))
        self.assertEqual(self.rules(complete), [])
        above = self.add(cf.task(3, entrega() + "\n" + REQUEST))
        self.assertEqual(self.rules(above), ["delivery-zone"])
        headed = self.add(cf.task(4, "## Pedido\n\n## Contexto\n\nTexto.\n\n## Critério de pronto\n\nOutro.\n\n" + entrega()))
        self.assertEqual(self.rules(headed), [])
        bare = self.add(cf.task(5, REQUEST + entrega(objective="")))
        self.assertEqual(self.rules(bare), ["objective"])

    def test_done_when_holds_1_to_5_items(self):
        for number, (items, expected) in enumerate(((0, ["done-when"]), (1, []), (5, []), (6, ["done-when"])), start=1):
            with self.subTest(items=items):
                page = self.add(cf.task(number, REQUEST + entrega(items)))
                self.assertEqual(self.rules(page), expected)

    def read_back(self, item):
        """The forms in which Notion may give a list item of a skeleton back."""
        return (item, item.replace("<", r"\<").replace(">", r"\>"), item.replace("<", r"\<"),
                item.replace("<", "&lt;").replace(">", "&gt;"), item.replace("- ", "- **", 1) + "**",
                item.replace("- ", '- <span color="gray">', 1) + "</span>", item.replace("- ", "* ", 1))

    def test_a_skeletons_placeholder_is_not_a_done_when_item(self):
        placeholder = "- <1 to 5 criteria someone can observe>"
        self.assertIn(placeholder, cf.contract()["skeletons"]["task"]["text"])
        real = "- Critério observável 1."
        for number, form in enumerate(self.read_back(placeholder), start=1):
            with self.subTest(form=form):
                page = self.add(cf.task(number, REQUEST + entrega(1).replace(real, form)))
                self.assertEqual(self.rules(page), ["done-when"])
                self.assertIn("0 list items (a placeholder", self.check(page)[1])
        about = self.add(cf.task(90, REQUEST + entrega(1).replace(real, "- A tela diz <1 to 5 criteria someone can observe>.")))
        self.assertEqual(self.rules(about), [])

    def test_a_placeholder_left_beside_a_real_done_when_item_is_a_finding(self):
        placeholder, real = "- <1 to 5 criteria someone can observe>", "- Critério observável 1."
        for number, form in enumerate(self.read_back(placeholder), start=1):
            for items in (1, 5):
                for where, pair in (("above", form + "\n" + real), ("below", real + "\n" + form)):
                    with self.subTest(form=form, items=items, where=where):
                        page = self.add(cf.task(number, REQUEST + entrega(items).replace(real, pair)))
                        self.assertEqual(self.rules(page), ["done-when"])
                        message = self.check(page)[1]
                        self.assertIn("placeholder", message)
                        self.assertRegex(message, r"Fill it .*or delete it")
                        self.assertNotIn("list items", message)  # 5 filled items are 5, not 6
        waiting = self.add(cf.task(90, REQUEST + entrega(1).replace(real, real + "\n" + placeholder), status="Not started"))
        self.assertClean(waiting)
        many = self.add(cf.task(91, REQUEST + entrega(6).replace(real, real + "\n" + placeholder)))
        self.assertEqual(self.rules(many), ["done-when", "done-when"])
        message = self.check(many)[1]
        self.assertIn("6 list items", message)
        self.assertRegex(message, r"Fill it .*or delete it")

    def test_a_placeholder_left_in_the_closing_is_a_finding(self):
        skeleton = OLD_SKELETONS["task"]
        empty = skeleton[skeleton.index("## Fechamento"):]
        changed, outside = [line for line in nonblank(empty) if line.startswith("- ")]
        delivered, real = REQUEST + entrega() + "\n", "- A tela exporta."
        no_code = REQUEST + entrega(prs=None) + "\n"

        def closing(*items):
            return "## Fechamento\n\n" + "\n".join(items) + "\n"

        def assert_left(page):
            self.assertEqual(self.rules(page), ["closing"])
            message = self.check(page)[1]
            self.assertIn("placeholder", message)
            self.assertRegex(message, r"Fill it .*or delete it")
            self.assertNotIn("list items", message)

        for number, forms in enumerate(zip(self.read_back(changed), self.read_back(outside)), start=1):
            for left in forms:
                with self.subTest(left=left):
                    page = self.add(cf.task(number, delivered + closing(real, left), status="Rollout", pr=PR_URL, summary=SUMMARY))
                    assert_left(page)
                    self.set_body(page, delivered + closing(left, real, real, real))
                    assert_left(page)
        for number, status in enumerate(("Rollout", "Done"), start=20):
            with self.subTest(status=status):
                assert_left(self.add(cf.task(number, delivered + closing(real, outside), status=status, pr=PR_URL, summary=SUMMARY)))
                assert_left(self.add(cf.task(number + 10, no_code + closing(real, outside), status=status, summary=SUMMARY)))
        assert_left(self.add(cf.task(40, no_code + empty, status="Done", summary=SUMMARY)))  # with no pull request too
        form = "## Prazo\n\nSexta.\n\n"
        assert_left(self.add(cf.task(41, form + closing(real, outside) + "\nPR: #12\n", status="Done", email="c@example.com",
                                     pr=PR_URL, summary=SUMMARY)))
        assert_left(self.add(cf.task(42, form + closing(real, outside), status="Done", email="c@example.com", summary=SUMMARY)))
        many = self.add(cf.task(43, delivered + closing(real, real, real, real, outside), status="Done", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(many), ["closing", "closing"])
        theirs = REQUEST + closing(real, outside) + "\n" + entrega() + "\n" + fechamento()
        for name, page in {
            "before the merged status": cf.task(50, delivered + closing(real, outside), status="Code Review", pr=PR_URL, summary=SUMMARY),
            "in progress": cf.task(51, delivered + closing(real, outside)),
            "the requester's own heading": cf.task(52, theirs, status="Done", pr=PR_URL, summary=SUMMARY),
            "filled, with no code": cf.task(53, no_code + closing(real, "- Fora do código: nada."), status="Done", summary=SUMMARY),
            "five items, with no code": cf.task(54, no_code + fechamento(5), status="Done", summary=SUMMARY),
            "both filled": cf.task(55, delivered + closing(real, "- Fora do código: nada."), status="Done", pr=PR_URL,
                                   summary=SUMMARY),
        }.items():
            with self.subTest(clean=name):
                self.assertEqual(self.rules(self.add(page)), [])

    def test_a_skeletons_placeholder_is_not_a_closing_item(self):
        skeleton = OLD_SKELETONS["task"]
        empty = skeleton[skeleton.index("## Fechamento"):]
        changed, outside = [line for line in nonblank(empty) if line.startswith("- ")]
        delivered = REQUEST + entrega() + "\n"
        for number, (one, two) in enumerate(zip(self.read_back(changed), self.read_back(outside)), start=1):
            with self.subTest(form=one):
                page = self.add(cf.task(number, delivered + f"## Fechamento\n\n{one}\n{two}\n", status="Rollout", pr=PR_URL,
                                        summary=SUMMARY))
                self.assertEqual(self.rules(page), ["closing"])
                self.assertIn("0 list items (a placeholder", self.check(page)[1])
        bold = self.add(cf.task(80, delivered + "## Fechamento\n\n" + outside.replace("- Fora do código:", "- **Fora do código:**"),
                                status="Rollout", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(bold), ["closing"])
        form = self.add(cf.task(81, "## Prazo\n\nSexta.\n\n" + empty + "\nPR: #12\n", status="Done", email="c@example.com",
                                pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(form), ["closing"])

    def test_a_second_closing_is_a_finding(self):
        skeleton = OLD_SKELETONS["task"]
        empty = skeleton[skeleton.index("## Fechamento"):]
        delivered = REQUEST + entrega() + "\n"
        bodies = {"the skeleton's, then nine items": delivered + empty + "\n" + fechamento(9),
                  "both filled": delivered + fechamento() + "\n" + fechamento(1),
                  "read back in bold": delivered + fechamento() + "\n" + fechamento(1).replace("## Fechamento", "## <b>Fechamento</b>")}
        for number, (name, body) in enumerate(bodies.items(), start=1):
            with self.subTest(case=name):
                page = self.add(cf.task(number, body, status="Rollout", pr=PR_URL, summary=SUMMARY))
                self.assertEqual(self.rules(page), ["closing"])
                self.assertIn("2 `## Fechamento`", self.check(page)[1])
        no_code = self.add(cf.task(10, REQUEST + entrega(prs=None) + "\n" + fechamento() + "\n" + fechamento(), status="Done",
                                   summary=SUMMARY))
        self.assertEqual(self.rules(no_code), ["closing"])
        form = self.add(cf.task(11, "## Prazo\n\nSexta.\n\n" + fechamento() + "\n" + fechamento() + "\nPR: #12\n",
                                status="Done", email="c@example.com", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(form), ["closing"])
        working = self.add(cf.task(12, delivered + empty + "\n" + empty))
        self.assertEqual(self.rules(working), [])
        review = self.add(cf.task(14, delivered + empty + "\n" + empty, status="Code Review", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(review), [])
        theirs = REQUEST + "## Fechamento\n\n- O do mês passado.\n\n" + entrega() + "\n" + fechamento()
        headed = self.add(cf.task(13, theirs, status="Rollout", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(headed), [])

    def test_the_pr_line_and_the_pr_property_agree(self):
        body_only = self.add(cf.task(1, full_task(prs="ledger-api #12"), status="Code Review", summary=SUMMARY))
        self.assertIn("pr-link", self.rules(body_only))
        property_only = self.add(cf.task(2, full_task(prs=None), status="Rollout", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(property_only), ["pr-link"])
        no_code = self.add(cf.task(3, full_task(prs=None, closing=0), status="Done", summary=SUMMARY))
        self.assertEqual(self.rules(no_code), [])
        form = self.add(cf.task(4, "## Prazo\n\nSexta.\n\n" + fechamento(), status="Done", email="c@example.com",
                                pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(form), ["pr-link"])
        self.set_body(form, "## Prazo\n\nSexta.\n\n" + fechamento() + "\nPR: #12\n")
        self.assertEqual(self.rules(form), [])

    def test_a_pr_line_in_the_request_is_the_words_of_who_asked(self):
        said = "## Pedido\n\nPRs: veja o #7 do portal.\n\n**PRs:** portal #8\n\n"
        both = self.add(cf.task(1, said + entrega() + "\n" + fechamento(), status="Code Review", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(both), [])
        none = "## Pedido\n\nPRs: os dois do mês passado não resolveram.\n\n"
        unnamed = self.add(cf.task(2, none + entrega() + "\n" + fechamento(), status="Code Review", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(unnamed), [])
        no_code = self.add(cf.task(3, said + entrega(prs=None), status="Done", summary=SUMMARY))
        self.assertEqual(self.rules(no_code), [])
        owed = self.add(cf.task(4, said + entrega(prs=None) + "\n" + fechamento(), status="Rollout", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(owed), ["pr-link"])
        form_body = "## Prazo\n\nPR: #7 não resolveu.\n\n"
        asked = self.add(cf.task(5, form_body + fechamento(), status="Done", email="c@example.com", summary=SUMMARY))
        self.assertEqual(self.rules(asked), [])
        unanswered = self.add(cf.task(6, form_body + fechamento(), status="Done", email="c@example.com", pr=PR_URL,
                                      summary=SUMMARY))
        self.assertEqual(self.rules(unanswered), ["pr-link"])
        answered = self.add(cf.task(7, form_body + fechamento() + "\nPR: #12\n", status="Done", email="c@example.com",
                                    pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(answered), [])

    def test_pr_open_owes_the_property_and_a_summary_of_at_most_200_characters(self):
        empty = self.add(cf.task(1, full_task(), status="Code Review", summary=SUMMARY))
        self.assertIn("pr-property", self.rules(empty))
        cases = {"x" * 200: [], "x" * 201: ["summary"], "uma linha\noutra linha": ["summary"], "": ["summary"]}
        for number, (summary, expected) in enumerate(cases.items(), start=2):
            with self.subTest(length=len(summary)):
                page = self.add(cf.task(number, full_task(), status="Code Review", pr=PR_URL, summary=summary or None))
                self.assertEqual(self.rules(page), expected)

    def test_merged_deployed_or_done_owes_the_summary_and_a_closing_of_1_to_3_items(self):
        done = self.add(cf.task(1, full_task(prs=None, closing=0), status="Done", summary=SUMMARY))
        self.assertEqual(self.rules(done), [])
        merged = self.add(cf.task(2, full_task(closing=0), status="Rollout", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(merged), ["closing"])
        for number, (items, expected) in enumerate(((1, []), (3, []), (4, ["closing"])), start=3):
            with self.subTest(items=items):
                page = self.add(cf.task(number, full_task(closing=items), status="Rollout", pr=PR_URL, summary=SUMMARY))
                self.assertEqual(self.rules(page), expected)
        no_summary = self.add(cf.task(9, full_task(), status="Done", pr=PR_URL))
        self.assertEqual(self.rules(no_summary), ["summary"])
        long_summary = self.add(cf.task(10, full_task(), status="Rollout", pr=PR_URL, summary="y" * 201))
        self.assertEqual(self.rules(long_summary), ["summary"])

    def test_a_form_ticket_owes_no_request_zone_and_closes_with_the_pr_line(self):
        form_body = "## Resultado Obtido Vs Esperado\n\nA tela mostra um erro.\n\n## Prazo\n\nSexta.\n"
        working = self.add(cf.task(1, form_body, email="c@example.com"))
        self.assertEqual(self.rules(working), [])
        review = self.add(cf.task(2, form_body, status="Code Review", email="c@example.com", pr=PR_URL))
        self.assertEqual(sorted(self.rules(review)), ["pr-link", "summary"])
        closed = self.add(cf.task(3, form_body + "\n" + fechamento(2) + "\nPR: [#12](" + PR_URL + ")\n", status="Done",
                                  email="c@example.com", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(closed), [])
        no_closing = self.add(cf.task(4, form_body + "\nPR: #12\n", status="Done", email="c@example.com", pr=PR_URL,
                                      summary=SUMMARY))
        self.assertEqual(self.rules(no_closing), ["pr-link", "closing"])  # with no closing, every line is the form's own
        with_request = self.add(cf.task(5, REQUEST, email="c@example.com"))
        self.assertEqual(sorted(self.rules(with_request)), ["delivery-zone", "done-when", "objective"])

    def test_a_status_written_in_the_body_is_a_finding(self):
        under_entrega = REQUEST + entrega().replace("**Onde:**", "**Status:** em rollout\n\n**Onde:**") + "\n" + fechamento()
        under_closing = full_task() + "\nStatus: Done\n"
        for number, (body, line) in enumerate(((under_entrega, "**Status:** em rollout"), (under_closing, "Status: Done")),
                                              start=1):
            with self.subTest(line=line):
                page = self.add(cf.task(number, body))
                code, out, _ = self.check(page)
                self.assertEqual(code, 1)
                self.assertTrue(out.startswith("status-in-body: "), out)
                self.assertIn(line.replace("**", ""), out)
        prose = self.add(cf.task(5, REQUEST.replace("planilha.", "planilha; o status do pedido aparece na tela.") + entrega()))
        self.assertEqual(self.rules(prose), [])

    def test_a_status_line_in_the_request_zone_is_the_words_of_who_asked(self):
        said = "Status: o sistema caiu de novo hoje."
        request = self.add(cf.task(1, "## Pedido\n\n" + said + "\n\n" + entrega()))
        self.assertEqual(self.rules(request), [])
        form_body = "## Resultado Obtido Vs Esperado\n\n" + said + "\n\n## Prazo\n\nSexta.\n"
        form = self.add(cf.task(2, form_body, email="c@example.com"))
        self.assertEqual(self.rules(form), [])
        closed = self.add(cf.task(3, form_body + "\n" + fechamento(2) + "\nPR: #12\nStatus: Done\n", status="Done",
                                  email="c@example.com", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(closed), ["status-in-body"])
        toggle = self.add(cf.project(4, cf.project_body(current=CURRENT, request="Pedido de quem pediu.\n" + said)))
        self.assertEqual(self.rules(toggle), [])
        current = self.add(cf.project(5, cf.project_body(current=CURRENT.replace("Na pesquisa.", "Status: Done"))))
        self.assertEqual(self.rules(current), ["status-in-body"])


SCOPE_OK = "- **12/11** · Entrou: a tela de regras. Decidido com quem pediu. CES de 7 para 9.\n"
CURRENT = ("### 🎯 Objetivo\n\nA equipe acompanha as faturas numa tela.\n\n### ✅ O que será feito\n\n- A tela.\n\n"
           "### 🚫 O que NÃO será feito\n\n- A cobrança por e-mail.\n\n### 🔗 Dependências\n\n- O acesso.\n\n"
           "### 🔎 Decisões\n\nNa pesquisa.\n\n### 🧾 Mudanças de escopo\n\n" + SCOPE_OK)


class ProjectRulesTest(CardCase):
    def test_a_project_page_owes_its_toggles_headings_order_and_dated_scope_lines(self):
        cases = [
            (cf.project_body(current=CURRENT), []),
            (cf.project_body(current=CURRENT, request=None), ["project-toggle"]),
            (cf.project_body(current=None), ["project-toggle"]),
            (cf.project_body(current=""), []),
            (cf.project_body(current="### 🔗 Dependências\n\n- O acesso.\n"), ["project-headings"] * 3),
            (cf.project_body(current=CURRENT.replace("### 🔎 Decisões\n\nNa pesquisa.\n\n", "")
                             + "\n### 🔎 Decisões\n\nNa pesquisa.\n"), ["project-order"]),
            (cf.project_body(current=CURRENT + "- 12/11 entrou a tela\n"), ["scope-log"]),
        ]
        for number, (body, expected) in enumerate(cases, start=1):
            with self.subTest(case=number):
                page = self.add(cf.project(number, body))
                self.assertEqual(self.rules(page), expected)


class RequestPinTest(CardCase):
    def pins(self):
        folder = self.home / ".cache" / "cdv-notion" / "card-pins"
        return sorted(folder.glob("*.json")) if folder.is_dir() else []

    def test_the_first_check_pins_a_digest_of_the_request_zone_not_its_text(self):
        request = "## Pedido\n\nO time de Zanzibar quer   a planilha\nde faturas.\n\n"
        page = self.add(cf.task(1, request + entrega()))
        self.assertClean(page)
        pins = self.pins()
        self.assertEqual(len(pins), 1)
        expected = hashlib.sha256("O time de Zanzibar quer a planilha de faturas.".encode()).hexdigest()
        self.assertEqual(json.loads(pins[0].read_text())["digest"], expected)
        project = self.add(cf.project(2, cf.project_body(current=CURRENT, request="Zanzibar pede uma tela.")))
        self.assertClean(project)
        self.assertEqual(len(self.pins()), 2)
        digests = {json.loads(p.read_text())["digest"] for p in self.pins()}
        self.assertIn(hashlib.sha256("Zanzibar pede uma tela.".encode()).hexdigest(), digests)
        for path in (self.home / ".cache" / "cdv-notion").rglob("*"):
            if path.is_file():
                self.assertNotIn("Zanzibar", path.read_text(encoding="utf-8", errors="replace"), path)

    def test_a_changed_request_zone_is_reported_until_accepted(self):
        page = self.add(cf.task(1, REQUEST + entrega()))
        self.assertClean(page)
        self.set_body(page, REQUEST + "\n\n" + entrega())
        self.assertClean(page)
        self.set_body(page, REQUEST.replace("planilha", "tabela") + entrega())
        code, out, _ = self.check(page)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("request-changed: "), out)
        self.assertIn("accept-request", out)
        code, out, err = cf.run_main(self.cc, ["accept-request", page])
        self.assertEqual(code, 0, err)
        self.assertClean(page)
        shutil.rmtree(self.home / ".cache" / "cdv-notion")
        self.set_body(page, REQUEST + entrega())
        self.assertClean(page)
        self.assertEqual(len(self.pins()), 1)

    def build(self, kind, number, request):
        """A clean card of this kind whose request is `request`; (page id, function that builds its body)."""
        if kind == "task":
            def body(text):
                return f"## Pedido\n\n{text}\n\n" + entrega()
            return self.add(cf.task(number, body(request))), body

        def body(text):
            return cf.project_body(current=CURRENT, request=text)
        return self.add(cf.project(number, body(request))), body

    def assertRequest(self, pairs, expected):
        """Each (name, text as pinned, text as read later) gives the rules `expected`, on both kinds."""
        for name, before, after in pairs:
            for kind in ("task", "project"):
                with self.subTest(kind=kind, change=name):
                    page, body = self.build(kind, 100 + len(self.fake.pages), before)  # a page of its own
                    self.assertClean(page)
                    self.set_body(page, body(after))
                    self.assertEqual(self.rules(page), expected)

    def test_a_change_inside_a_code_fence_of_the_request_is_reported(self):
        log = "O erro:\n\n```\nfalha no boleto 10\n```\n\nObrigado."
        nested = "````\n```\n## Entrega\n```\nfalha no boleto 10\n````"
        self.assertRequest([
            ("one word", log, log.replace("boleto 10", "boleto 99")),
            ("with a language", log.replace("```\nf", "```text\nf"), log.replace("```\nf", "```text\nf").replace("10", "99")),
            ("a tilde fence", log.replace("```", "~~~"), log.replace("```", "~~~").replace("10", "99")),
            ("inside a list item", "- O erro:\n\n  ```\n  boleto 10\n  ```", "- O erro:\n\n  ```\n  boleto 99\n  ```"),
            ("stars are text in a fence", "```\nselect **\n```", "```\nselect\n```"),
            ("a tag is text in a fence", "```\n<b>x</b>\n```", "```\nx\n```"),
            ("a longer fence around a shorter one", nested, nested.replace("boleto 10", "boleto 99")),
            ("after a line that only starts like the closing mark", "```\na\n```js\n**10**\n```", "```\na\n```js\n10\n```"),
        ], ["request-changed"])
        self.assertRequest([
            ("after a line with the marks inline", "```x``` é o nome.\n\n**fim**", "```x``` é o nome.\n\n<b>fim</b>"),
            ("whitespace", log, log.replace("falha no", "falha   no")),
            ("the language alone", log, log.replace("```\nf", "```text\nf")),
            ("the fence's own marks", log, log.replace("```", "~~~~")),
            ("the same", nested, nested),
        ], [])
        for number, kind in enumerate(("task", "project"), start=1):
            with self.subTest(fetched=kind):
                page, body = self.build(kind, number, nested)
                code, out, err = cf.run_main(self.n, ["fetch", page])
                self.assertEqual(code, 0, err)
                self.assertTrue(self.cc.pin_from_fetch_output(out))
                self.assertClean(page)
                self.set_body(page, body(nested.replace("boleto 10", "boleto 99")))
                self.assertEqual(self.rules(page), ["request-changed"])

    def test_a_repointed_link_mention_or_date_in_the_request_is_reported(self):
        one, two = "a" * 32, "b" * 32
        repointed = {
            "a mention of a page": '<mention url="https://app.notion.com/p/{}">Plano</mention>',
            "a mention of a person": 'Com <mention url="user://{}">Ana Lima</mention>, hoje.',
            "a mention with no text": '<mention url="https://app.notion.com/p/{}" />',
            "single quotes": "<mention url='user://{}'>Ana</mention>",
            "a mention inside bold": '**veja <mention url="user://{}">Ana</mention>**',
            "a markdown link": "[o plano](https://app.notion.com/p/{})",
            "a markdown link with a title": '[o plano](https://app.notion.com/p/{} "Plano")',
            "a link tag": '<a href="https://example.com/{}">o plano</a>',
            "underscores in a link": "[x](https://example.com/__{}__/y)",
            "a bare address": "https://example.com/{}",
            "the query of a link": "[x](https://example.com/y?id={})",
            "the query of a bookmark": '<bookmark source="https://example.com/y?id={}" />',
            "a child page": '<page url="https://app.notion.com/p/{}">Anexo</page>',
            "a database": '<database url="https://app.notion.com/p/{}">Base</database>',
            "an embed": '<embed source="https://example.com/{}" />',
            "a file": '<file source="https://example.com/{}.txt">nota</file>',
            "a block not loaded": '<unknown url="https://app.notion.com/p/{}" alt="x" />',
        }
        pairs = [(name, text.format(one), text.format(two)) for name, text in repointed.items()]
        day = '<date start="2026-11-22" />'
        pairs += [
            ("the day of a date", "Até " + day, "Até " + day.replace("11-22", "12-30")),
            ("the end of a date", '<date start="2026-11-22" end="2026-11-23" />', '<date start="2026-11-22" end="2026-11-24" />'),
            ("the hour of a date", '<date start="2026-11-22" start-time="09:00" />', '<date start="2026-11-22" start-time="18:00" />'),
            ("a mention taken out", f'<mention url="user://{one}">Ana</mention> pediu', "Ana pediu"),
            ("a link taken out", f"[Ana](https://example.com/{one}) pediu", "Ana pediu"),
            ("a word that only looks like a tag", "envie para <cliente> hoje", "envie para <fornecedor> hoje"),
            ("words behind the name of a tag", "envie <file do cliente> hoje", "envie <file do fornecedor> hoje"),
            ("a tag as text in inline code", "use `<b>` aqui", "use `<i>` aqui"),
            ("an escaped tag", "use \\<b> aqui", "use \\<i> aqui"),
            ("stars in inline code", "`**x**`", "`x`"),
            ("stars typed by hand", "\\*x\\*", "x"),
            ("marks that only close", "5* x* y", "5 x y"),
            ("marks that only open", "*a *b", "a b"),
            ("a mark alone", "*a b", "a b"),
            ("underscores in a bare address", "https://example.com/_a_/y", "https://example.com/a/y"),
            ("a caption in an attribute", '<img src="https://example.com/x.png" alt="boleto" />', '<img src="https://example.com/x.png" alt="extrato" />'),
            ("a cell of a table", "<table>\n<tr><td>10</td><td>0</td></tr>\n</table>", "<table>\n<tr><td>1</td><td>00</td></tr>\n</table>"),
            ("a caption", "![tela do boleto](https://example.com/x.png)", "![tela do extrato](https://example.com/x.png)"),
        ]
        self.assertRequest(pairs, ["request-changed"])
        self.assertRequest([
            ("bold", "o **pedido** chegou", "o pedido chegou"),
            ("bold as a tag", "o pedido chegou", "o <b>pedido</b> chegou"),
            ("bold around a space", "**Nota: **urgente", "<b>Nota: </b>urgente"),
            ("italics", "o *pedido* e o _prazo_", "o <i>pedido</i> e o <em>prazo</em>"),
            ("bold italics", "***pedido***", "pedido"),
            ("strikethrough", "o ~~pedido~~", "o <s>pedido</s>"),
            ("underline", "o <u>pedido</u>", "o pedido"),
            ("colour", 'o <span color="red">pedido</span>', 'o <span color="blue_bg">pedido</span>'),
            ("colour alone", 'o <span color="red">pedido</span>', "o pedido"),
            ("the colour of a callout", '<callout icon="⚡" color="red">\nAviso\n</callout>', '<callout color="blue_bg">\nAviso\n</callout>'),
            ("inline code as a tag", "a `SELECT * FROM x_y` b", "a <code>SELECT \\* FROM x\\_y</code> b"),
            ("bold around a link", f"**[x](https://example.com/{one})**", f"<b>[x](https://example.com/{one})</b>"),
            ("bold around an address", "**https://example.com/x**", "https://example.com/x"),
            ("bold in the words of a mention", f'<mention url="user://{one}">**Ana**</mention>', f'<mention url="user://{one}">Ana</mention>'),
            ("an entity in an address", "[x](https://example.com/y?a=1&b=2)", "[x](https://example.com/y?a=1&amp;b=2)"),
            ("an entity in a tag", '<a href="https://example.com/y?a=1&b=2">x</a>', '<a href="https://example.com/y?a=1&amp;b=2">x</a>'),
            ("an underscore escaped in a link", "[x](https://example.com/a_b)", "[x](https://example.com/a\\_b)"),
            ("the order of a tag's attributes", '<date start="2026-11-22" end="2026-11-23" />', '<date end="2026-11-23" start="2026-11-22"/>'),
            ("two bold words", "**a** e **b**", "<b>a</b> e b"),
            ("bold with italics inside", "**a *b* c**", "a b c"),
            ("a mark with no pair", "**a** 5* b", "a 5\\* b"),
            ("stars that are text", "2 * 3 e snake__case", "2 \\* 3 e snake\\_\\_case"),
        ], [])
        page = self.add(cf.task(9, "## Pedido\n\nO pedido.\n\n" + entrega().replace("**Objetivo:**", '<a href="https://x">**Objetivo:**</a>')))
        self.assertClean(page)  # labels are compared as plain text, every tag dropped
        # A long pasted line of loose marks is read in one pass (about 0.1 s; a search per mark takes minutes)
        started = time.monotonic()
        for mark in ("_a ", "*a ", "**a ", "~~a ", "__a "):
            self.cc.digest(mark * 40000)
        self.assertLess(time.monotonic() - started, 60)

    def test_a_renamed_mention_in_the_request_is_the_same_request(self):
        one, two = "a" * 32, "b" * 32
        page = f'<mention url="https://app.notion.com/p/{one}">Plano</mention>'
        person = f'<mention url="user://{one}">Ana Lima</mention>'
        self.assertRequest([
            ("a page renamed", f"Veja {page} hoje", f"Veja {page} hoje".replace("Plano", "Plano de faturas")),
            ("a person renamed", f"Com {person}, hoje", f"Com {person}, hoje".replace("Ana Lima", "Ana Costa")),
            ("no name shown", page, page.replace("Plano", "")),
            ("a mention that closes itself", page, f'<mention url="https://app.notion.com/p/{one}" />'),
            ("single quotes", page.replace('"', "'"), page.replace("Plano", "Outro")),
            ("two on one line", f"{page} e {person}", f"{page} e {person}".replace("Plano", "Outro").replace("Ana", "Bia")),
            ("inside bold", f"**veja {page}**", f"<b>veja {page}</b>".replace("Plano", "Outro")),
            ("in a list item", f"- {page}: ver", f"- {page}: ver".replace("Plano", "Outro")),
            ("in a table cell", f"<tr><td>{page}</td></tr>", f"<tr><td>{page}</td></tr>".replace("Plano", "Outro")),
            ("a name with a bracket", page, page.replace("Plano", "Plano [1")),
            ("a name with a backquote", f"{page} e `x`", f"{page} e `x`".replace("Plano", "O ` Plano")),
            ("a name with a star and one after", f"{page} 5 * 3 *fim", f"{page} 5 * 3 *fim".replace("Plano", "*Plano")),
            ("a name with an escaped tag", page, page.replace("Plano", "Plano \\</mention> \\<mention>")),
            ("a name with a tag", page, page.replace("Plano", "<b>Plano</b><br />novo")),
        ], [])
        self.assertRequest([
            ("a page, another target", page, page.replace(one, two)),
            ("a person, another target", person, person.replace(one, two)),
            ("another target and the same name", f"{page} e {person}", f"{page} e {person}".replace(f"user://{one}", f"user://{two}")),
            ("the words around it", f"Veja {page} hoje", f"Veja {page} amanhã"),
            ("the words between two", f"{page} e {person}", f"{page} ou {person}"),
            ("the words after one that closes itself", f'<mention url="user://{one}" /> pediu {page}',
             f'<mention url="user://{one}" /> cancelou {page}'),
            ("the words after one with no end", f'<mention url="user://{one}"> pediu {page}',
             f'<mention url="user://{one}"> cancelou {page}'),
            ("the target after one with no end", f'<mention url="user://{one}"> pediu {page}',
             f'<mention url="user://{one}"> pediu {page}'.replace(f"/p/{one}", f"/p/{two}")),
            ("the words up to a loose end", f'<mention url="user://{one}" /> pediu</mention> hoje',
             f'<mention url="user://{one}" /> cancelou</mention> hoje'),
            ("the words of a link up to a loose end", f'<a href="https://example.com/{one}">plano</a></mention>',
             f'<a href="https://example.com/{one}">texto</a></mention>'),
            ("a mention with no target","<mention>Ana</mention>", "<mention>Bia</mention>"),
            ("a mention with an empty target", '<mention url="">Ana</mention>', '<mention url="">Bia</mention>'),
            ("a mention as text in inline code", f"`{page}`", f"`{page}`".replace("Plano", "Outro")),
            ("a mention as text in a fence", f"```\n{page}\n```", f"```\n{page}\n```".replace("Plano", "Outro")),
            ("the words of a markdown link", f"[o plano](https://app.notion.com/p/{one})", f"[o texto](https://app.notion.com/p/{one})"),
            ("the words of a link tag", f'<a href="https://example.com/{one}">plano</a>', f'<a href="https://example.com/{one}">texto</a>'),
            ("the hour of a date", '<date start="2026-11-22" start-time="09:00" />', '<date start="2026-11-22" start-time="18:00" />'),
        ], ["request-changed"])
        # A long line of mentions that never close is read in one pass
        started = time.monotonic()
        self.cc.digest(f'<mention url="user://{one}">a ' * 20000)
        self.assertLess(time.monotonic() - started, 60)

    def test_a_picture_or_file_read_again_with_another_signature_is_the_same_request(self):
        signed = "https://files.example.com/space/tela.png?X-Sig=111&X-Date=1"
        again = "https://files.example.com/space/tela.png?X-Sig=222&amp;X-Date=2"
        held = {
            "a picture": "![tela do boleto]({})",
            "a picture with no caption": "![]({})",
            "a picture with a title": '![tela]({} "Tela")',
            "a picture in a list": "- veja ![tela]({}) aqui",
            "brackets in the caption": "![tela \\[1\\] do [boleto]]({})",
            "a picture inside a link": "[![tela]({})](https://example.com/y?id=1)",
            "a picture tag": '<image source="{}">tela</image>',
            "an img tag": '<img src="{}" alt="tela" />',
            "a file": '<file source="{}">tela.png</file>',
            "a pdf": '<pdf source="{}">tela</pdf>',
            "an audio": '<audio source="{}">tela</audio>',
            "a video": '<video source="{}">tela</video>',
        }
        self.assertRequest([(name, text.format(signed), text.format(again)) for name, text in held.items()], [])
        self.assertRequest([(name + ", another address", text.format(signed), text.format(signed.replace("tela.png", "nota.png")))
                            for name, text in held.items()], ["request-changed"])
        self.assertRequest([
            ("the caption", f"![tela do boleto]({signed})", f"![tela do extrato]({signed})"),
            ("the caption of a file", f'<file source="{signed}">boleto</file>', f'<file source="{signed}">extrato</file>'),
            ("the link around a picture", f"[![tela]({signed})](https://example.com/y?id=1)", f"[![tela]({signed})](https://example.com/y?id=2)"),
            ("a link after a picture", f"![tela]({signed}) [x](https://example.com/y?id=1)", f"![tela]({signed}) [x](https://example.com/y?id=2)"),
            ("a link after a loose mark", "ok![ e [x](https://example.com/y?id=1)", "ok![ e [x](https://example.com/y?id=2)"),
            ("the page of a pdf", f'<pdf source="{signed}#page=2">x</pdf>', f'<pdf source="{signed}#page=3">x</pdf>'),
            ("a video on a player's page", '<video source="https://video.example.com/watch?v=1">x</video>',
             '<video source="https://video.example.com/watch?v=2">x</video>'),
            ("a picture taken out", f"antes ![tela]({signed})", "antes"),
        ], ["request-changed"])

    def test_a_hosted_file_shown_as_an_embed_is_a_file(self):
        # A file kept in Notion comes back with a signed query and the block it belongs to, whatever block shows it
        hosted = "https://files.example.com/space/painel.html?X-Sig={}#notion_record=block." + cf.uid(0xF11E)
        player = "https://video.example.com/watch?v={}"
        embed, video = '<embed source="{}" />', '<video source="{}">x</video>'
        self.assertRequest([("an embed", embed.format(hosted.format(1)), embed.format(hosted.format(2))),
                            ("a video with no extension", video.format(hosted.format(1).replace(".html", "")),
                             video.format(hosted.format(2).replace(".html", "")))], [])
        self.assertRequest([
            ("another file", embed.format(hosted.format(1)), embed.format(hosted.format(1).replace("painel", "nota"))),
            ("an embedded page", embed.format(player.format(1)), embed.format(player.format(2))),
            ("a link to one", f"[x]({hosted.format(1)})", f"[x]({hosted.format(2)})"),
            ("an embed taken out", "antes\n\n" + embed.format(hosted.format(1)), "antes"),
        ], ["request-changed"])


class ReadingTimeTest(CardCase):
    """The time a reading takes follows the length of the text, not the shape of one line. Each input is
    long enough that a pattern which retries cannot end inside the limit, and is read in a small part of it."""

    def test_runs_of_backquotes_in_the_request(self):
        for line, words in (
            ("a `*x*` b", "a *x* b"), ("a ``x ` *y*`` b", "a x ` *y* b"), ("`*a*` e `*b*`", "*a* e *b*"),
            ("\\``*a*` b", "`*a* b"), ("`a\\` *b*", "a\\ b"),  # a run after an escaped one; no escape inside the code
            ("``*a*` b", "``a` b"), ("`*a*`` b", "`a`` b"), ("``` `*a*` ``", "``` *a* ``"),  # a run nothing closes is text
        ):
            with self.subTest(line=line):
                self.assertEqual(self.cc.request_words(line), words)
        with cf.cpu_limit():
            self.cc.digest("a" + "`" * 100000)
            self.cc.digest(" ".join("`" * length for length in range(1, 1501)))

    def test_spaces_and_marks_inside_a_heading(self):
        for line, read in (("## x ##", (2, "x")), ("  ## Entrega  ", (2, "Entrega")), ("# a # #", (1, "a #")), ("### a#", (3, "a")),
                           ("## ##", (2, "")), ("# a  b", (1, "a  b")), ("##", None), ("##x", None), ("####### x", None)):
            with self.subTest(line=line):
                self.assertEqual(self.cc.heading(line), read)
        with cf.cpu_limit():
            for run in (" " * 100000, "#" * 100000, " #" * 50000):
                self.assertEqual(self.cc.heading(f"# a{run}x")[0], 1)

    def test_open_tags_in_the_title_of_a_toggle(self):
        for title, read in (("## <b>O pedido</b>", "O pedido"), ('<span color="red">x</span> < y', "x < y"), ("a <b", "a <b"), ("<> a", "<> a")):
            with self.subTest(title=title):
                self.assertEqual(self.cc.toggles(["<toggle>", title, "\tx", "</toggle>"]), [(read, ["\tx"])])
        with cf.cpu_limit():
            self.cc.toggles(["<toggle>", "a" + "<" * 200000, "</toggle>"])

    def test_spaces_in_the_parent_line_of_a_fetch_output(self):
        output = f"id: {uid(0xE1)}\nparent: data source Tasks%s({cf.DS_TASKS})\nbody:\n## Pedido\n\nO pedido.\n\n## Entrega\n"
        with cf.cpu_limit():
            self.assertTrue(self.cc.pin_from_fetch_output(output % (" " * 200000)))
            self.assertFalse(self.cc.pin_from_fetch_output(output.replace(uid(0xE1), uid(0xE2)) % (" " * 200000 + "x ")))


class FailureTest(CardCase):
    def test_no_token_exits_3_and_an_unreadable_page_exits_4_with_the_client_message(self):
        page = self.add(cf.task(1, ""))
        with mock.patch.dict(os.environ, {"NOTION_API_TOKEN": ""}):
            for verb in ("check", "accept-request"):
                code, out, err = cf.run_main(self.cc, [verb, page])
                self.assertEqual((code, out), (3, ""), verb)
                self.assertIn("notion auth login", err)
        code, out, err = self.check(uid(0x6999))
        self.assertEqual((code, out), (4, ""))
        self.assertIn("404", err)
        self.fake.on("GET", f"/v1/pages/{page}", lambda r: (403, {"object": "error", "status": 403,
                                                               "code": "restricted_resource", "message": "no"}))
        code, out, err = self.check(page)
        self.assertEqual((code, out), (4, ""))
        self.assertIn("403", err)

        def unreachable(*args, **kwargs):
            raise ConnectionError("network is down")

        self.n.TRANSPORT = unreachable
        code, out, err = self.check(page)
        self.assertEqual((code, out), (4, ""))
        self.assertIn("could not reach", err)


class CutBodyTest(CardCase):
    """A page whose body the client could not read whole (the read is marked `truncated`)."""

    LINE = re.compile(r"\A[^\n]*body[^\n]*too long to read whole[^\n]*\n\Z")

    def cut(self, built):
        page = self.add(built)
        self.fake.cut.append(page)
        return page

    def pins(self):
        folder = self.home / ".cache" / "cdv-notion" / "card-pins"
        return sorted(folder.glob("*.json")) if folder.is_dir() else []

    def test_a_cut_body_has_its_properties_judged_and_nothing_of_its_body(self):
        nobody = {"assignee": (), "requester": (), "type_": None}
        people = ["people", "people", "type"]
        status = "**Status:** em andamento\n"
        cases = [
            ("an empty body", cf.task(1, ""), ["request-zone", "delivery-zone", "objective", "done-when"], []),
            ("labels and people", cf.task(2, REQUEST + "## Entrega\n", **nobody), ["objective", "done-when"] + people, people),
            ("too many criteria", cf.task(3, REQUEST + entrega(items=6)), ["done-when"], []),
            ("a status in the body", cf.task(4, REQUEST + entrega() + status), ["status-in-body"], []),
            ("a status in the body, not started", cf.task(5, status, status="Not started"), ["status-in-body"], []),
            ("a pull request only in the body", cf.task(6, REQUEST + entrega(), status="Code Review", summary=SUMMARY),
             ["pr-link", "pr-property"], ["pr-property"]),
            ("a pull request only in the property", cf.task(7, REQUEST + entrega(prs=None), status="Code Review", pr=PR_URL,
                                                            summary=SUMMARY), ["pr-link"], []),
            ("pull request open with nothing filled", cf.task(8, full_task(closing=0, prs=None), status="Code Review", **nobody),
             people + ["pr-property", "summary"], people + ["pr-property", "summary"]),
            ("a long summary and no closing", cf.task(9, full_task(closing=0), status="Rollout", pr=PR_URL, summary="z" * 201),
             ["summary", "closing"], ["summary"]),
            ("too many closing items", cf.task(10, full_task(closing=4), status="Done", pr=PR_URL, summary=SUMMARY), ["closing"], []),
            ("a form ticket", cf.task(11, "## Prazo\n\nSexta.\n", status="Done", email="c@example.com", pr=PR_URL),
             ["pr-link", "summary", "closing"], ["summary"]),
            ("a project with no toggle", cf.project(1, "Texto.\n"), ["project-toggle", "project-toggle"], []),
            ("a project with no heading", cf.project(2, cf.project_body(current="Texto.\n\n### 🧾 Mudanças de escopo\n12/11 entrou")),
             ["project-headings"] * 3 + ["scope-log"], []),
        ]
        for name, built, whole, expected in cases:
            with self.subTest(case=name):
                page = self.add(built)
                self.assertEqual(sorted(self.rules(page)), sorted(whole))
                self.assertEqual(self.check(page)[2], "")  # a body read whole says nothing
                self.fake.cut.append(page)
                self.assertEqual(self.rules(page), expected)
                code, out, err = self.check(page)
                self.assertEqual((code, len(out.splitlines())), (1 if expected else 0, len(expected)))
                self.assertRegex(err, self.LINE)
                self.assertEqual(self.rules(page, "--body-replaced"), expected)

    def test_a_cut_body_pins_no_request_and_compares_none(self):
        for number, (kind, body) in enumerate((("task", REQUEST + entrega()), ("project", cf.project_body(current=CURRENT))), 1):
            with self.subTest(kind=kind):
                page = self.add(getattr(cf, kind)(number, body))
                before = len(self.pins())
                self.fake.cut.append(page)
                code, out, err = self.check(page)
                self.assertEqual((code, out), (0, ""))
                self.assertRegex(err, self.LINE)
                self.assertEqual(len(self.pins()), before)
                code, out, err = cf.run_main(self.cc, ["accept-request", page])
                self.assertEqual(code, 0, err)
                self.assertIn("nothing was pinned", out)
                self.assertRegex(err, self.LINE)
                self.assertEqual(len(self.pins()), before)
                self.fake.cut.remove(page)
                self.assertClean(page)
                self.assertEqual(len(self.pins()), before + 1)
                pinned = [path.read_text() for path in self.pins()]
                changed = body.replace("planilha", "tabela").replace("O pedido como chegou", "Outro pedido")
                self.set_body(page, changed)
                self.fake.cut.append(page)
                code, out, err = self.check(page)
                self.assertEqual((code, out), (0, ""))
                self.assertRegex(err, self.LINE)
                cf.run_main(self.cc, ["accept-request", page])
                self.assertEqual([path.read_text() for path in self.pins()], pinned)
                self.fake.cut.remove(page)
                self.assertEqual(self.rules(page), ["request-changed"])

        early = self.cut(cf.task(9, "Cortado antes do pedido.\n"))
        code, out, err = cf.run_main(self.cc, ["accept-request", early])
        self.assertEqual((code, out), (0, f"{early} was not read whole; nothing was pinned\n"))
        self.assertRegex(err, self.LINE)

    def test_a_cut_body_of_a_page_that_is_not_judged_says_nothing(self):
        for name, built in (("not a card", cf.row(1, cf.DS_WIKI)), ("older than the pattern", cf.task(1, "", created="2026-10-31T10:00:00.000Z")),
                            ("someone else's", cf.task(2, "", assignee=(BRUNO,)))):
            with self.subTest(page=name):
                page = self.cut(built if isinstance(built, tuple) else (built, ""))
                self.assertEqual(self.check(page), (0, "", ""))


FINDING = re.compile(r"^[a-z][a-z-]+: [^\n]+\. [^\n]+$")


class OutputTest(CardCase):
    def everything_wrong(self):
        body = "Status: em andamento\n\n" + entrega(items=7) + "\n" + REQUEST + fechamento(5)
        return self.add(cf.task(1, body, status="Rollout", assignee=(), requester=(), type_=None, pr=PR_URL,
                                summary="z" * 230))

    def test_findings_are_one_line_each_in_at_most_2000_characters(self):
        page = self.everything_wrong()
        code, out, _ = self.check(page)
        self.assertEqual(code, 1)
        lines = out.splitlines()
        self.assertGreaterEqual(len(lines), 6)
        for line in lines:
            self.assertRegex(line, FINDING)
        self.assertLessEqual(len(out), 2000)
        self.assertIn("Status: em andamento", out)
        long_scope = "".join(f"- 1{i % 10}/11 entrou uma parte grande do escopo que ninguém datou direito\n"
                             for i in range(80))
        project = self.add(cf.project(2, cf.project_body(current=CURRENT + long_scope)))
        code, out, _ = self.check(project)
        self.assertEqual(code, 1)
        self.assertLessEqual(len(out), 2000)
        self.assertTrue(out.splitlines()[-1].startswith("more: "), out[-200:])

    def test_json_lists_rule_message_and_fix(self):
        page = self.everything_wrong()
        code, text, _ = self.check(page)
        code_json, out, _ = self.check(page, "--json")
        self.assertEqual((code, code_json), (1, 1))
        found = json.loads(out)
        self.assertIsInstance(found, list)
        for item in found:
            self.assertEqual(sorted(item), ["fix", "message", "rule"])
        self.assertEqual([f"{i['rule']}: {i['message']}. {i['fix']}" for i in found], text.splitlines())


class ReadOnlyTest(CardCase):
    def test_the_checker_reads_through_fetch_only_and_writes_nothing(self):
        verbs = []
        real_main = self.n.main

        def spy(argv=None):
            verbs.append(argv[0])
            return real_main(argv)

        self.n.main = spy
        page = self.add(cf.task(1, full_task(), status="Rollout", pr=PR_URL))
        project = self.add(cf.project(2, cf.project_body(current=CURRENT)))
        for argv in (["check", page], ["check", page, "--body-replaced", "--json"], ["accept-request", page],
                     ["check", project], ["accept-request", project]):
            cf.run_main(self.cc, argv)
        self.assertTrue(verbs)
        self.assertEqual(set(verbs), {"fetch"})
        for call in self.fake.calls:
            self.assertNotIn(call.method, ("PATCH", "DELETE", "PUT"), call.path)
            if call.method == "POST":
                self.assertFalse(call.path.startswith(("/v1/pages", "/v1/comments")), call.path)


EMPTY_PARAGRAPHS = ("<p />", "<p/>", "<empty-block/>")


class ReadBackTest(CardCase):
    """Notion reads bold back as <b>...</b>, escapes an underscore and an ampersand, wraps a coloured
    label in a span and writes an empty paragraph as a tag line: the same card, the same result."""

    @staticmethod
    def read_back(body):
        body = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", body)
        return body.replace("_", "\\_")

    def test_the_read_back_form_reads_as_the_written_one(self):
        written = full_task().replace("Critério observável 1.", "Critério observável em snake_case 1.")
        number = 0
        for objective in ("Exportar as faturas.", ""):
            for body in (written.replace("Exportar as faturas do mês numa planilha.", objective),):
                both = []
                for form in (body, self.read_back(body)):
                    number += 1
                    page = self.add(cf.task(number, form, status="Rollout", pr=PR_URL, summary=SUMMARY))
                    both.append(self.rules(page))
                self.assertEqual(both[0], both[1])
                self.assertEqual(both[0], [] if objective else ["objective"])
        self.assertIn("<b>Objetivo:</b>", self.read_back(written))
        prs = self.add(cf.task(20, self.read_back(full_task(prs="ledger-api #12")), status="Code Review", summary=SUMMARY))
        self.assertIn("pr-link", self.rules(prs))
        form = self.add(cf.task(21, "## Prazo\n\nSexta.\n\n" + fechamento() + "\n<b>PR:</b> #12\n", status="Done",
                                email="c@example.com", pr=PR_URL, summary=SUMMARY))
        self.assertEqual(self.rules(form), [])
        scope = self.add(cf.project(22, cf.project_body(current=CURRENT.replace("**12/11**", "<b>12/11</b>"))))
        self.assertEqual(self.rules(scope), [])
        status = self.add(cf.task(23, full_task() + "\n<b>Status:</b> Done\n"))
        self.assertEqual(self.rules(status), ["status-in-body"])
        for offset, empty in enumerate(EMPTY_PARAGRAPHS):
            with self.subTest(empty=empty):
                body = full_task().replace("**Pronto quando:**\n\n", "**Pronto quando:**\n" + empty + "\n")
                body = body.replace("## Entrega\n\n", "## Entrega\n" + empty + "\n")
                page = self.add(cf.task(30 + offset, body, status="Rollout", pr=PR_URL, summary=SUMMARY))
                self.assertEqual(self.rules(page), [])
                log = self.add(cf.project(40 + offset, cf.project_body(current=CURRENT + empty + "\n")))
                self.assertEqual(self.rules(log), [])
        coloured = full_task().replace("**Objetivo:**", '<span color="blue"><b>Objetivo:</b></span>')
        self.assertEqual(self.rules(self.add(cf.task(50, coloured, status="Rollout", pr=PR_URL, summary=SUMMARY))), [])
        for offset, date in enumerate(('<span color="red"><b>12/11</b></span>', '**<span color="red">12/11</span>**')):
            with self.subTest(date=date):
                body = cf.project_body(current=CURRENT.replace("**12/11**", date))
                self.assertEqual(self.rules(self.add(cf.project(60 + offset, body))), [])
        unbold = cf.project_body(current=CURRENT.replace("**12/11**", '<span color="red">12/11</span>'))
        self.assertEqual(self.rules(self.add(cf.project(62, unbold))), ["scope-log"])
        entity = cf.project_body(current=CURRENT).replace("Discovery & Define", "Discovery &amp; Define")
        self.assertIn("Discovery &amp; Define", entity)
        self.assertEqual(self.rules(self.add(cf.project(51, entity))), [])

    def test_the_request_digest_is_the_same_for_both_forms(self):
        written = "## Pedido\n\nO **time** de cobrança quer o arquivo faturas_do_mes.csv.\n\n"
        self.assertEqual(self.cc.digest(written), self.cc.digest(self.read_back(written)))
        self.assertNotEqual(self.cc.digest(written), self.cc.digest(written.replace("cobrança", "vendas")))
        for empty in EMPTY_PARAGRAPHS:
            self.assertEqual(self.cc.digest(written), self.cc.digest(written.replace("\n\nO ", "\n" + empty + "\nO ")))
        self.assertEqual(self.cc.digest("Contas a pagar & receber."), self.cc.digest("Contas a pagar &amp; receber."))
        page = self.add(cf.task(1, written + entrega()))
        self.assertClean(page)
        self.set_body(page, self.read_back(written + entrega()))
        self.assertClean(page)
        self.set_body(page, self.read_back(written + "<empty-block/>\n" + entrega()))
        self.assertClean(page)


PROBLEM = "**Problema:** A tela de faturas não deixa baixar a lista; a equipe de cobrança copiava uma por uma.\n\n"
ASKED = "A equipe de cobrança quer baixar as faturas do mês numa planilha."
PLAN_A = '<mention url="https://app.notion.com/p/0000e0010000400080000000000e0001">Plano técnico: faturas (billing-api)</mention>'
PLAN_B = '<mention url="https://app.notion.com/p/0000e0010000400080000000000e0002">Plano técnico: faturas (billing-web)</mention>'


def resumo(changes=2, problem=PROBLEM):
    """`## Resumo` as a person reads it; `changes` None leaves `**O que muda:**` out (the request moment)."""
    text = "## Resumo\n\n" + problem
    if changes is not None:
        text += "**O que muda:**\n\n" + "".join(f"- Muda a coisa {i} para quem pediu.\n" for i in range(1, changes + 1)) + "\n"
    return text + "**Telas:**\n\n"


def delivery(items=3, where="billing-api", plan=None, prs="billing-api #12"):
    lines = ["## Entrega", "", "**Pronto quando:**", ""] + [f"- Critério observável {i}." for i in range(1, items + 1)]
    lines += ["", "**Fora desta entrega:** notas fiscais.", "", f"**Onde:** {where}", ""]
    lines += [f"**Plano:** {plan}", ""] if plan else []
    lines += [f"**PRs:** {prs}", ""] if prs else []
    return "\n".join(lines)


def folded(inside):
    return "<toggle>\nPara o agente\n\n" + inside.strip("\n") + "\n</toggle>\n"


def request(asked=ASKED):
    return f"## Pedido\n\n{asked}\n\n"


def reader_card(changes=2, asked=ASKED, **entrega_args):
    """A card of the layout a person reads, whole: clean from the plan moment to done."""
    return resumo(changes) + folded(request(asked) + delivery(**entrega_args))


class ReaderLayoutTest(CardCase):
    """The layout of a card created on or after `since` (criteria 24 to 28)."""

    def new(self, number, body, **properties):
        return self.add(cf.task(number, body, created=cf.CREATED_NEW, **properties))

    def test_a_card_of_the_new_layout_is_clean_at_each_moment(self):
        asked_only = resumo(changes=None) + folded(request())
        moments = {
            "request arrives": dict(body=asked_only, status="Not started", assignee=(), type_=None),
            "request arrives, from the skeleton's toggle": dict(
                body=resumo(changes=None) + folded(request() + "## Entrega\n\n**Pronto quando:**\n\n- <1 to 5 criteria someone can observe>\n"),
                status="Not started"),
            "plan approved": dict(body=reader_card(prs=None), status="In progress"),
            "pull request open": dict(body=reader_card(), status="Code Review", pr=PR_URL, summary=SUMMARY),
            "merged or deployed": dict(body=reader_card(), status="Rollout", pr=PR_URL, summary=SUMMARY),
            "validated": dict(body=reader_card(changes=3), status="Done", pr=PR_URL, summary=SUMMARY),
            "done with no code": dict(body=reader_card(changes=1, prs=None), status="Done", summary=SUMMARY),
        }
        for number, (moment, card) in enumerate(moments.items(), start=1):
            with self.subTest(moment=moment):
                self.assertEqual(self.rules(self.new(number, card.pop("body"), **card)), [])

    def test_the_request_moment_owes_resumo_first_with_problema(self):
        empty = self.new(1, "", status="Not started")
        self.assertEqual(self.rules(empty), ["reader-zone", "problem"])
        bare = self.new(2, resumo(changes=None, problem="**Problema:**\n\n") + folded(request()), status="Not started")
        self.assertEqual(self.rules(bare), ["problem"])
        self.assertIn("`**Problema:**` is missing", self.check(bare)[1])
        placeholder = "**Problema:** <what the thing is, what was wrong>\n\n"
        unfilled = self.new(3, resumo(changes=None, problem=placeholder) + folded(request()), status="Not started")
        self.assertEqual(self.rules(unfilled), ["problem"])
        gone = self.new(4, resumo(problem=""), status="In progress")
        self.assertIn("problem", self.rules(gone))
        for number, status in enumerate(("Archived", "On Hold/Blocked"), start=10):  # a status that owes nothing
            with self.subTest(status=status):
                self.assertClean(self.new(number, "Pedido atendido em outro card.\n", status=status))

    def test_resumo_is_the_first_thing_on_the_card(self):
        below = self.new(1, "Uma nota solta.\n\n" + reader_card(prs=None))
        self.assertEqual(self.rules(below), ["reader-zone"])
        self.assertIn("`## Resumo` is not the first thing on the card", self.check(below)[1])
        after = self.new(2, folded(request() + delivery(prs=None)) + "\n" + resumo())
        self.assertEqual(self.rules(after), ["reader-zone"])
        theirs = "## Resumo\n\nO resumo de quem pediu.\n\n"  # a heading of who asked is not the card's
        asked = self.new(3, resumo() + folded("## Pedido\n\n" + theirs + delivery(prs=None)))
        self.assertEqual(self.rules(asked), [])
        only_theirs = self.new(4, folded("## Pedido\n\n" + theirs + delivery(prs=None)))
        self.assertEqual(self.rules(only_theirs), ["reader-zone", "problem", "what-changes"])
        self.assertIn("the card has no `## Resumo` zone", self.check(only_theirs)[1])

    def test_what_changes_holds_1_to_3_items_from_the_plan_moment(self):
        for number, (items, expected) in enumerate(((0, ["what-changes"]), (1, []), (3, []), (4, ["what-changes"])), start=1):
            with self.subTest(items=items):
                page = self.new(number, reader_card(changes=items, prs=None))
                self.assertEqual(self.rules(page), expected)
                if expected:
                    self.assertIn(f"`**O que muda:**` has {items} list items, not 1 to 3", self.check(page)[1])
        missing = self.new(10, reader_card(changes=None, prs=None))
        self.assertEqual(self.rules(missing), ["what-changes"])
        self.assertIn("`**O que muda:**` is missing", self.check(missing)[1])
        waiting = self.new(11, reader_card(changes=None, prs=None), status="Not started")  # owed from the plan moment
        self.assertEqual(self.rules(waiting), [])
        placeholder = [line for line in nonblank(DOOR_5) if line.startswith("- <1 to 3 items")][0]
        left = self.new(12, reader_card(prs=None).replace("- Muda a coisa 1 para quem pediu.", placeholder))
        self.assertEqual(self.rules(left), ["what-changes"])
        self.assertIn("placeholder", self.check(left)[1])

    def test_pedido_and_entrega_live_inside_the_toggle(self):
        cases = {
            "the request outside": (resumo() + request() + folded(delivery(prs=None)), "`## Pedido` is outside"),
            "the delivery outside": (resumo() + folded(request()) + "\n" + delivery(prs=None), "`## Entrega` is outside"),
            "no toggle": (resumo() + request() + delivery(prs=None), "`## Pedido` and `## Entrega` are outside"),
            "another toggle": (resumo() + folded(request() + delivery(prs=None)).replace("Para o agente", "Detalhes"),
                               "`## Pedido` and `## Entrega` are outside"),
        }
        for number, (name, (body, said)) in enumerate(cases.items(), start=1):
            with self.subTest(case=name):
                page = self.new(number, body)
                self.assertEqual(self.rules(page), ["agent-toggle"])
                self.assertIn(said + " the toggle `Para o agente`", self.check(page)[1])
        for number, (zone, rule) in enumerate((("Pedido", "request-zone"), ("Entrega", "delivery-zone")), start=10):
            with self.subTest(missing=zone):
                body = resumo() + folded(request() if zone == "Entrega" else delivery(prs=None))
                self.assertIn(rule, self.rules(self.new(number, body)))
        above = self.new(20, resumo() + folded(delivery(prs=None) + "\n" + request()))
        self.assertEqual(self.rules(above), ["delivery-zone"])
        for number, (items, expected) in enumerate(((0, ["done-when"]), (5, []), (6, ["done-when"])), start=30):
            with self.subTest(done_when=items):
                self.assertEqual(self.rules(self.new(number, reader_card(items=items, prs=None))), expected)

    def test_what_a_toggle_holds_reads_the_same_when_a_read_indents_it(self):
        indented = "\n".join("\t" + line if line.strip() else line for line in (request() + delivery(prs=None)).splitlines())
        page = self.new(1, resumo() + "<toggle>\nPara o agente\n\n" + indented + "\n</toggle>\n")
        self.assertEqual(self.rules(page), [])
        self.set_body(page, resumo() + "<toggle>\n\tPara o agente\n\n" + indented.replace("\t- Critério observável 1.\n", "") + "\n</toggle>\n")
        self.assertEqual(self.rules(page), [])
        self.set_body(page, resumo() + "<toggle>\nPara o agente\n\n" + re.sub(r"\t- [^\n]+\n", "", indented) + "\n</toggle>\n")
        self.assertEqual(self.rules(page), ["done-when"])

    def test_objetivo_and_fechamento_left_the_card(self):
        closing = self.new(1, reader_card(prs=None) + "\n## Fechamento\n\n- Mudou a coisa.\n")
        self.assertEqual(self.rules(closing), ["old-layout"])
        self.assertIn("`## Fechamento`", self.check(closing)[1])
        objective = self.new(2, reader_card(prs=None).replace("**Pronto quando:**", "**Objetivo:** Exportar as faturas.\n\n**Pronto quando:**"))
        self.assertEqual(self.rules(objective), ["old-layout"])
        self.assertIn("`**Objetivo:**`", self.check(objective)[1])
        early = self.new(3, resumo(changes=None) + folded(request()) + "\n## Fechamento\n\n- Nada.\n", status="Not started")
        self.assertEqual(self.rules(early), ["old-layout"])
        theirs = "Objetivo: reduzir o trabalho manual.\n\n## Fechamento\n\n- O do mês passado.\n\n"  # the words of who asked
        asked = self.new(4, resumo() + folded(request(ASKED + "\n\n" + theirs.strip()) + delivery(prs=None)))
        self.assertEqual(self.rules(asked), [])
        merged = self.new(5, reader_card(), status="Rollout", pr=PR_URL, summary=SUMMARY)  # no closing zone is owed
        self.assertEqual(self.rules(merged), [])

    def test_the_request_inside_the_toggle_is_pinned_as_it_is_outside_it(self):
        page = self.new(1, reader_card(asked="O time de Zanzibar quer   a planilha\nde faturas.", prs=None))
        self.assertClean(page)
        pins = sorted((self.home / ".cache" / "cdv-notion" / "card-pins").glob("*.json"))
        self.assertEqual(len(pins), 1)
        expected = hashlib.sha256("O time de Zanzibar quer a planilha de faturas.".encode()).hexdigest()
        self.assertEqual(json.loads(pins[0].read_text())["digest"], expected)
        self.set_body(page, reader_card(asked="O time de Zanzibar quer a planilha de faturas.", changes=3, items=1, prs=None))
        self.assertClean(page)  # the card's own zones changed, the request did not
        self.set_body(page, reader_card(asked="O time de Zanzibar quer a tabela de faturas.", prs=None))
        code, out, _ = self.check(page)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("request-changed: "), out)
        self.assertEqual(cf.run_main(self.cc, ["accept-request", page])[0], 0)
        self.assertClean(page)

    def test_a_request_with_no_delivery_yet_ends_where_the_toggle_closes(self):
        body = resumo(changes=None) + folded(request("Zanzibar pede uma tela.")) + "\nUma nota depois do toggle.\n"
        page = self.new(1, body, status="Not started")
        self.assertClean(page)
        self.set_body(page, body.replace("Uma nota depois", "Outra nota depois"))
        self.assertClean(page)
        self.set_body(page, body.replace("uma tela", "duas telas"))
        self.assertEqual(self.rules(page), ["request-changed"])
        self.assertEqual(self.cc.card_request("task", body, self.cc.names({})).strip(), "Zanzibar pede uma tela.")

    def test_a_fetch_output_pins_the_request_inside_the_toggle_only_when_it_reaches_its_end(self):
        def output(page, body):
            return f"id: {page}\nparent: data source Tasks ({cf.DS_TASKS})\nbody:\n{body}"

        whole = resumo(changes=None) + folded(request("Zanzibar pede uma tela."))
        cut = self.new(1, whole, status="Not started")
        self.assertFalse(self.cc.pin_from_fetch_output(output(cut, whole[: whole.index("</toggle>")])))  # may be cut
        self.assertIsNone(self.cc.read_pin(cut))
        self.assertTrue(self.cc.pin_from_fetch_output(output(cut, whole)))
        self.assertEqual(self.cc.read_pin(cut), hashlib.sha256("Zanzibar pede uma tela.".encode()).hexdigest())
        planned = self.new(2, reader_card(asked="Zanzibar pede uma tela.", prs=None))
        self.assertTrue(self.cc.pin_from_fetch_output(output(planned, reader_card(asked="Zanzibar pede uma tela.", prs=None))))
        self.assertEqual(self.cc.read_pin(planned), self.cc.read_pin(cut))

    def test_plano_takes_one_page_per_repository(self):
        two = "billing-api, billing-web"
        cases = {
            "two repositories, two plans": (two, f"{PLAN_A} · {PLAN_B}", []),
            "two repositories, the first plan": (two, PLAN_A, []),
            "one repository, one plan": ("billing-api", PLAN_A, []),
            "one repository, two plans": ("billing-api", f"{PLAN_A} · {PLAN_B}", ["plan"]),
            "two repositories, three plans": (two, f"{PLAN_A} · {PLAN_B} · {PLAN_A}", ["plan"]),
            "plans as links": ("billing-api", "[um](https://example.com/a) · [dois](https://example.com/b)", ["plan"]),
        }
        for number, (name, (where, plan, expected)) in enumerate(cases.items(), start=1):
            with self.subTest(case=name):
                page = self.new(number, reader_card(where=where, plan=plan, prs=None))
                self.assertEqual(self.rules(page), expected)
        code, out, _ = self.check(self.new(20, reader_card(where="billing-api", plan=f"{PLAN_A} · {PLAN_B}", prs=None)))
        self.assertIn("mentions 2 pages and `**Onde:**` names 1 repository", out)

    def test_a_card_of_a_project_owes_no_requester(self):
        project = uid(0x8001)
        owner_asked = self.new(1, reader_card(prs=None), requester=(), project=project)
        self.assertEqual(self.rules(owner_asked), [])
        waiting = self.new(2, resumo(changes=None) + folded(request()), status="Not started", requester=(), project=project)
        self.assertEqual(self.rules(waiting), [])
        another = self.new(3, reader_card(prs=None), requester=())
        self.assertEqual(self.rules(another), ["people"])
        self.assertIn("'Requester' is empty", self.check(another)[1])
        nobody = self.new(4, reader_card(prs=None), requester=(), assignee=(), project=project)
        self.assertEqual(self.rules(nobody), ["people"])  # the assignee is still owed
        self.assertIn("'Assignee' is empty", self.check(nobody)[1])
        old = self.add(cf.task(5, full_task(prs=None, closing=0), requester=(), project=project))
        self.assertEqual(self.rules(old), ["people"])  # the layout before `since` keeps its rule

    def test_the_day_a_card_was_created_picks_its_layout(self):
        since = cf.contract()["names"]["since"]
        eve = (datetime.date.fromisoformat(since) - datetime.timedelta(days=1)).isoformat()
        day_before, on_the_day = f"{eve}T23:59:59.000Z", f"{since}T00:00:00.000Z"
        old_body, new_body = full_task(prs=None, closing=0), reader_card(prs=None)
        cases = {
            "old layout, the day before": (old_body, day_before, []),
            "new layout, the day before": (new_body, day_before, []),  # rewritten: it opens on `## Resumo`
            "old layout, on the day": (old_body, on_the_day, ["reader-zone", "problem", "agent-toggle", "old-layout", "what-changes"]),
            "new layout, on the day": (new_body, on_the_day, []),
        }
        for number, (name, (body, created, expected)) in enumerate(cases.items(), start=1):
            with self.subTest(case=name):
                self.assertEqual(self.rules(self.add(cf.task(number, body, created=created))), expected)
        merged = dict(status="Rollout", pr=PR_URL, summary=SUMMARY)
        closed_old = self.add(cf.task(10, full_task(), created=day_before, **merged))
        self.assertEqual(self.rules(closed_old), [])
        no_closing = self.add(cf.task(11, full_task(closing=0), created=day_before, **merged))
        self.assertEqual(self.rules(no_closing), ["closing"])  # the old layout still owes its closing
        self.assertEqual(self.rules(self.add(cf.task(12, reader_card(), created=on_the_day, **merged))), [])

    def test_a_card_created_before_since_that_opens_on_resumo_is_held_to_the_new_layout(self):
        since = cf.contract()["names"]["since"]
        eve = (datetime.date.fromisoformat(since) - datetime.timedelta(days=1)).isoformat()
        old = dict(created=f"{eve}T23:59:59.000Z")
        merged = dict(status="Rollout", pr=PR_URL, summary=SUMMARY)
        rewritten = self.add(cf.task(1, reader_card(), **old, **merged))
        self.assertEqual(self.rules(rewritten), [])  # complete in the new layout: no closing, no objective owed
        blank_first = self.add(cf.task(2, "\n\n" + reader_card(prs=None), **old))
        self.assertEqual(self.rules(blank_first), [])
        closing = self.add(cf.task(3, reader_card() + "\n" + fechamento(), **old, **merged))
        self.assertEqual(self.rules(closing), ["old-layout"])
        self.assertIn("`## Fechamento`", self.check(closing)[1])
        half = self.add(cf.task(4, resumo(changes=None) + request() + entrega(prs=None), **old))
        self.assertEqual(self.rules(half), ["agent-toggle", "old-layout", "what-changes"])
        # Left as it was: the layout it was written in, with its closing.
        untouched = self.add(cf.task(5, full_task(), **old, **merged))
        self.assertEqual(self.rules(untouched), [])
        self.assertEqual(self.rules(self.add(cf.task(6, full_task(closing=0), **old, **merged))), ["closing"])
        # `## Resumo` somewhere on the card, but not first: still the layout it was written in.
        below = self.add(cf.task(7, full_task(prs=None, closing=0) + "\n" + resumo(), **old))
        self.assertEqual(self.rules(below), [])
        noted = self.add(cf.task(8, "Uma nota solta.\n\n" + reader_card(prs=None), **old))
        self.assertEqual(self.rules(noted), ["objective"])
        theirs = self.add(cf.task(9, "## Pedido\n\n## Resumo\n\nO resumo de quem pediu.\n\n" + entrega(prs=None), **old))
        self.assertEqual(self.rules(theirs), [])
        # A project of the owner: no requester is owed once the card is in the new layout.
        project = uid(0x8002)
        self.assertEqual(self.rules(self.add(cf.task(10, reader_card(prs=None), requester=(), project=project, **old))), [])

    def test_a_card_older_than_the_pattern_is_judged_only_when_it_opens_on_resumo(self):
        ancient = dict(created="2026-10-31T23:59:00.000Z")  # before `old_layout_since` of this case
        self.assertClean(self.add(cf.task(1, full_task(prs=None, closing=0).replace("**Objetivo:**", "**Meta:**"), **ancient)))
        self.assertClean(self.add(cf.task(2, "Uma nota solta.\n\n" + resumo(changes=None), **ancient)))
        rewritten = self.add(cf.task(3, reader_card(prs=None), **ancient))
        self.assertClean(rewritten)
        broken = self.add(cf.task(4, reader_card(changes=None, prs=None) + "\n" + fechamento(), **ancient))
        self.assertEqual(self.rules(broken), ["old-layout", "what-changes"])
        self.assertEqual(self.rules(broken, "--body-replaced"), ["old-layout", "what-changes"])
        other = self.add(cf.task(5, reader_card(changes=None, prs=None), assignee=(BRUNO,), **ancient))
        self.assertClean(other)  # someone else's card is still theirs
        form = self.add(cf.task(6, "## Resumo\n\nO formulário.\n", email="ana@example.com", status="Code Review", **ancient))
        self.assertClean(form)  # a form ticket has no such layout

    def test_a_machine_moves_since_and_a_card_before_both_days_is_not_judged(self):
        self.settings({"me": ME, "card": {"since": "2026-11-10", "old_layout_since": cf.SINCE}})
        new = self.add(cf.task(1, reader_card(prs=None)))  # created on 20 Nov, after the machine's `since`
        self.assertEqual(self.rules(new), [])
        self.assertIn("reader-zone", self.rules(self.add(cf.task(2, full_task(prs=None, closing=0)))))
        ancient = self.add(cf.task(3, "", created="2026-10-31T23:59:00.000Z"))
        self.assertClean(ancient)
        self.assertEqual(self.rules(ancient, "--body-replaced"), ["request-zone", "delivery-zone", "objective", "done-when"])
        self.settings({"me": ME, "card": {"since": "2026-10-01", "old_layout_since": cf.SINCE}})  # no window for the old layout
        self.assertIn("reader-zone", self.rules(ancient))
        self.settings({"card": {"old_layout_since": "25/11/2026"}})
        code, out, err = self.check(new)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("card.old_layout_since", err)


class MomentTest(CardCase):
    """`check --moment`: what a run's after-PR path asks after its merge and after its deploy
    (criteria 30 and 31 of the usage review release)."""

    def new(self, number, **properties):
        return self.add(cf.task(number, reader_card(), created=cf.CREATED_NEW, pr=PR_URL, summary=SUMMARY, **properties))

    def test_a_card_before_the_moment_is_a_finding_and_one_at_it_is_clean(self):
        for moment in ("merged", "deployed"):
            for number, (status, expected) in enumerate({"In progress": ["moment"], "Code Review": ["moment"],
                                                         "Rollout": [], "Done": []}.items(), start=1):
                with self.subTest(moment=moment, status=status):
                    page = self.new(number, status=status)
                    self.assertEqual(self.rules(page, "--moment", moment), expected)
                    self.assertEqual(self.rules(page), [])  # without the flag the status is not asked
        code, out, _ = self.check(self.new(9, status="Code Review"), "--moment", "merged")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"^moment: the status is 'Code Review', before the merged moment\. Run the merged or "
                              r"deployed moment of cdv-notion-ticket on \S+, which sets the status 'Rollout'\n$")

    def test_the_moment_is_asked_of_any_card_the_run_delivered_and_only_of_a_card(self):
        theirs = self.new(1, status="Code Review", assignee=(BRUNO,))
        self.assertClean(theirs)
        self.assertEqual(self.rules(theirs, "--moment", "merged"), ["moment"])
        old = self.add(cf.task(2, "", status="Code Review", created="2026-10-31T23:59:00.000Z"))
        self.assertClean(old)
        self.assertEqual(self.rules(old, "--moment", "deployed"), ["moment"])
        wiki = cf.row(3, cf.DS_WIKI)
        self.fake.add(wiki, "A page of the wiki.\n")
        self.assertEqual(self.rules(wiki["id"], "--moment", "merged"), ["moment"])
        self.assertIn("is not a task card or a form ticket", self.check(wiki["id"], "--moment", "merged")[1])
        # The moment comes first, then what the card still owes at it.
        late = self.add(cf.task(4, reader_card(changes=0), created=cf.CREATED_NEW, status="In progress"))
        self.assertEqual(self.rules(late, "--moment", "merged"), ["moment", "what-changes"])
        code, _, err = self.check(late, "--moment", "validated")
        self.assertEqual(code, 2)
        self.assertIn("--moment", err)

    def test_after_holds_the_moment_until_the_card_is_edited_after_the_event(self):
        # The status alone cannot tell the deployed moment from the merged one (both are 'Rollout'),
        # nor a card moved there before the merge: `--after` asks for a write after the event.
        event = "2026-12-10T15:00:40Z"
        for moment in ("merged", "deployed"):
            for number, (edited, expected) in enumerate({
                    "2026-12-10T14:59:00.000Z": ["moment"],  # written before the event
                    "2026-12-10T15:00:00.000Z": ["moment"],  # the same minute, as Notion keeps it
                    None: ["moment"],                        # no edit time read
                    "2026-12-10T15:01:00.000Z": [],          # written after it
                    "2026-12-10T12:01:00.000-03:00": [],     # the same, in another zone
            }.items(), start=1):
                with self.subTest(moment=moment, edited=edited):
                    page = self.new(number, status="Rollout")
                    if edited:
                        self.fake.pages[page]["last_edited_time"] = edited
                    self.assertEqual(self.rules(page, "--moment", moment, "--after", event), expected)
                    self.assertEqual(self.rules(page, "--moment", moment), [])  # without the time, the status alone
        page = self.new(9, status="Rollout")
        self.fake.pages[page]["last_edited_time"] = "2026-12-10T14:59:00.000Z"
        code, out, _ = self.check(page, "--moment", "deployed", "--after", event)
        self.assertEqual(code, 1)
        self.assertRegex(out, r"^moment: the card was last edited at 2026-12-10T14:59:00\.000Z, not after the deployed "
                              r"event \(2026-12-10T15:00:40Z\): the deployed moment is not written\. Run the merged or "
                              r"deployed moment of cdv-notion-ticket on \S+; Notion keeps the edit time to the minute")
        # A card before the moment gets the status finding, once, whatever its edit time.
        early = self.new(10, status="Code Review")
        self.fake.pages[early]["last_edited_time"] = "2026-12-10T15:01:00.000Z"
        self.assertIn("the status is 'Code Review'", self.check(early, "--moment", "merged", "--after", event)[1])
        self.assertEqual(self.rules(early, "--moment", "merged", "--after", event), ["moment"])
        # `--after` goes with `--moment` and takes a time.
        for flags in (("--after", event), ("--moment", "merged", "--after", "yesterday")):
            code, _, err = self.check(page, *flags)
            self.assertEqual(code, 2, flags)
            self.assertIn("--after", err)


if __name__ == "__main__":
    unittest.main()

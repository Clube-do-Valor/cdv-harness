# The card contract

What a Notion card holds, in which order, within which limits, and which moment writes each part.
Every skill that writes a card writes it from here; `scripts/card_contract.py` holds a card to it,
and the `card-check` hook runs that check after every card write. The hook takes the pages from the
lines the client prints and, on a call that ended well, from the `notion update` calls it can read in
the command: a write whose output is hidden inside any other shape than a list, a pipeline, a
redirection, `bash -c`, a wrapper (`env`, `timeout`, `nice`, `nohup`, `time`, `exec`, `command`,
`sudo`), the body of `if`, `for`, `while` or `until`, a command substitution or an interpreter in
front of the client (a script, `eval` or `xargs`, for example) is not seen. The card is read by the business
in pt-BR, so the zone titles and labels are pt-BR and fixed; the text inside them follows the card.

The names of the workspace (data sources, properties, statuses, toggles) are the names map in
`scripts/card-contract.json`; this file calls them by role (the summary property, the pull request
open status). A machine replaces a default with a key of the same role under `card` in
`~/.config/cdv-notion/config.json`, for example `{"card": {"status": {"pull_request_open": "Em revisão"}}}`.

The map holds two days. `since` is the day the layout below starts: a task card created on or after
it opens on `## Resumo`. A task card created before `since` and left as it was is held to the layout
it was written in ([The layout before `since`](#the-layout-before-since)) and never to the one below.
`old_layout_since` is the day the pattern started: a card created before both days is never judged,
unless a write replaces its whole body. A task card created before `since` whose first line is
`## Resumo` was rewritten: it is held to the layout below, whatever day it was created, before
`old_layout_since` too.

## The three kinds of card

| Kind | What tells it | Zones, in order |
| --- | --- | --- |
| Task card | a page of the tasks source that is not a form ticket | `## Resumo`, then the toggle `Para o agente` holding `## Pedido` and `## Entrega` |
| Form ticket | a page of the tasks source whose form e-mail property is filled and whose body has no `## Pedido` | the form's own sections, as the form wrote them, then `## Fechamento` |
| Project page | a page of the projects source | the request toggle, the current toggle, the checklist toggle |

Any other page (a plan page under a task, a sprint, a page of another source) is not a card.

### Task card

The card opens on the part a person reads; what an agent works from is one click away, folded.

- `## Resumo` is the first thing on the card and holds the labels `**Problema:**`, `**O que muda:**`
  and `**Telas:**`, in that order. `**Problema:**` says in plain words what the thing is, what was
  wrong, who it affected and how it was found. It says only what the request, its comments and the
  code say: what they do not say is left out, never guessed. `**O que muda:**` is followed by 1 to 3
  list items: what will change for who asked, rewritten at the closing as what changed, with
  `Fora do código:` for what was done or is pending outside the code. `**Telas:**` holds the
  screenshots of the QA: when the `qa` stage of a run ends, the screenshot of each passed step, in
  step order, each alone on its line with the step's text as its caption
  (`![<the step>](file-upload://<id>)`, the block `qa_report.py upload` prints). A screenshot that
  could not be uploaded is a line `- <file name>: envio falhou - <the failure>` under the images.
- The toggle `Para o agente` holds `## Pedido` and `## Entrega`, in that order.
- `## Pedido` holds the request as it arrived, in the words of who asked. It is never rewritten: a
  body someone else wrote goes under `## Pedido` without changing a word.
- `## Entrega` holds the labels `**Pronto quando:**`, `**Fora desta entrega:**`, `**Onde:**`,
  `**Plano:**` and `**PRs:**`, in that order. `**Pronto quando:**` is followed by 1 to 5 list items
  someone can observe. `**Plano:**` mentions the child page that holds the approved plan; a card with
  no plan has no `**Plano:**` line. A delivery in two repositories is one card with one plan and one
  pull request per repository: `**Plano:**` takes one page mention per repository named in
  `**Onde:**`, separated by ` · `. `**PRs:**` lists every pull request as `<repository> #<n>`,
  separated by ` · `.
- `**Objetivo:**` and `## Fechamento` are not on the card: the summary property and
  `**O que muda:**` say what they said.

### Form ticket

The form's sections stay as the form wrote them. At closing the ticket gains `## Fechamento` with 1
to 3 list items and the line `PR: #<n>` linked to the pull request; a ticket closed with no code
change gets the summary property only. A form ticket kept in a merge of requests has its own sections
moved once, unchanged, under a new `## Pedido`, and is a task card from then on.

### Project page

- The request toggle holds the briefing as it arrived; no skill writes in it.
- The current toggle holds the project as it stands, under these sub-headings, in this order:
  `### 🎯 Objetivo`, `### ✅ O que será feito`, `### 🚫 O que NÃO será feito`, `### 🔗 Dependências`,
  `### 🔎 Decisões`, `### 🧾 Mudanças de escopo`. The first three are owed as soon as the toggle
  holds text.
- Each line under `### 🧾 Mudanças de escopo` starts with a bold `dd/mm` date followed by ` · `.
- The checklist toggle holds the effort score table; the score property holds its total.

## Limits

- `**Pronto quando:**` holds 1 to 5 list items.
- `**O que muda:**` holds 1 to 3 list items, from the plan approved moment on.
- `## Fechamento`, on a form ticket and on a card of the layout before `since`, holds 1 to 3 list items.
- `**Plano:**` holds at most one page mention per repository of `**Onde:**`.
- An item that is still a placeholder of a skeleton (`- <what changed for who asked>`) is not an item.
  One left beside a filled item is a finding until it is filled or deleted; in `## Fechamento` a
  placeholder left is judged from the merged status on, with or without a pull request.
- A card holds one `## Fechamento`: a second one is a finding from the merged status on.
- The summary property holds one sentence of at most 200 characters on one line: what changed for
  who asked. It is the first sentence of the pull request's TL;DR, copied unchanged.
- No status in the body: a line that starts with the status property's name and a colon is a finding,
  except inside the words of who asked (the request zone of a task, the request toggle of a project,
  a form ticket's own sections above `## Fechamento`), which no rule asks to rewrite.

## The five moments of a task

| Moment | What it writes | Status role |
| --- | --- | --- |
| Request arrives | `## Resumo` with `**Problema:**`, the request under `## Pedido` in the toggle, and the properties: the requester, the type and, when someone else asked or it is a bug, the request tag | not started |
| Plan approved, or work starts on a track with no plan | `**O que muda:**` as what will change, `## Entrega` and the plan page (a child page of the card, `Plano técnico: <card title>`), plus the assignee, the type and the current sprint | in progress |
| Pull request open | the `**PRs:**` line, the pull request property and the summary property | pull request open |
| Merged or deployed | `**O que muda:**` rewritten as what changed | merged or deployed |
| Validated by who asked | nothing in the body | done |

The requester is who asked. A card created for a project whose owner asked has no requester: the
project already says who.

A run that merges or deploys by itself (`after_pr.py run` of `cdv-rollout`) holds its next step until
the card is at that moment: `card_contract.py check <card> --moment merged` (or `deployed`) reports
the finding `moment` while the card's status is before it, whoever the card belongs to. The run
passes `--after <time>`, the time of its merge or of its tag: the finding stays while the card was
not edited after that time, so a card already at that status before the event does not pass. Notion
keeps a page's edit time to the minute, so a write in the same minute as the event does not count:
write it again a minute later. The QA
screenshots under `**Telas:**` are written when the `qa` stage ends and set no status.

A card whose request another card absorbed gets the archived status and, as the first line of its
body, `Pedido atendido em <key of the kept card>.`

## Skeletons

`card_contract.py skeleton <kind>` prints each of these, ready to paste. Text between `<` and `>` is
filled per card; the titles, the labels and their order are fixed. Blank lines are not part of the
contract, and neither is the way Notion writes inline formatting back (bold reads back as
`<b>...</b>`, an underscore as `\_`, an ampersand as `&amp;`, a coloured label inside a `<span>`):
the checker compares titles, labels and dates as plain text, with every inline tag dropped and
backslash and entity escapes undone. An empty paragraph, which a fetch returns as a line holding
only `<p />` or `<empty-block/>`, is a blank line.

Task card, with a plan (`skeleton task`):

```markdown
## Resumo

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
```

Task card without a plan (`skeleton task-small`):

```markdown
## Resumo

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

**PRs:** <repository> #<n> · <repository> #<n>
</toggle>
```

Form ticket at closing (`skeleton form-closing`), appended after the form's own sections:

```markdown
## Fechamento

- <what changed for who asked>
- Fora do código: <what was done or is pending outside the code>

PR: #<n>
```

Project page (`skeleton project`), what goes inside the current toggle:

```markdown
### 🎯 Objetivo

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
```

A scope line with no change of score ends `CES sem mudança.`; `Entrou:` or `Saiu:` is left out when
nothing entered or left.

## The check

`card_contract.py check <ref> [--body-replaced] [--json]` reads the card through the `cdv-notion`
client's `notion fetch` and never writes to Notion. It prints one line per finding,
`<rule>: <what is wrong>. <what to write>`, at most 2,000 characters in all; `--json` prints the same
findings as a list of objects with `rule`, `message` and `fix`.

| Exit | Meaning |
| --- | --- |
| `0` | the card is clean, is not a card, was created before both `since` and `old_layout_since` and does not open on `## Resumo`, or names people none of whom is this machine's person (unless `--body-replaced`) |
| `1` | findings |
| `2` | the command, or the settings file, is wrong |
| `3` | no usable Notion token (`notion auth login`) |
| `4` | the page cannot be read (403, 404, Notion unreachable) |

What a task owes grows with its status. Archived and a status the map does not name owe nothing of
the body. Not started owes `## Resumo` as the first thing on the card, with `**Problema:**`. In
progress owes `**O que muda:**` with 1 to 3 items, `## Pedido` and `## Entrega` with
`**Pronto quando:**`, the assignee, the type and the requester (a card of a project owes no
requester). Pull request open owes the pull request property and the summary, and the `**PRs:**`
line (on a form ticket `PR: #<n>`) and the property agree from then on (such a line in the words of
who asked is theirs, not the card's). Merged, deployed and done owe the summary. From not started
on, `## Pedido` or `## Entrega` outside the toggle `Para o agente` is a finding, and so is each of
`**Objetivo:**` and `## Fechamento` (outside the words of who asked). A form ticket never owes
`## Resumo`, `## Pedido` nor `## Entrega`, and keeps `## Fechamento` when it has a pull request.

| Rule | What it finds on a task card |
| --- | --- |
| `reader-zone` | no `## Resumo`, or one that is not the first thing on the card |
| `problem` | `**Problema:**` missing from `## Resumo`, or with no text |
| `what-changes` | `**O que muda:**` missing, with fewer than 1 or more than 3 items, or with a placeholder left |
| `agent-toggle` | `## Pedido` or `## Entrega` outside the toggle `Para o agente` |
| `old-layout` | `**Objetivo:**` or `## Fechamento` on the card |
| `plan` | `**Plano:**` with more page mentions than `**Onde:**` names repositories |

### The layout before `since`

A task card created before `since` (and on or after `old_layout_since`) keeps the zones it was
written in, `## Pedido`, `## Entrega`, `## Fechamento`, and the check holds it to them, never to the
layout above: in progress owes `## Pedido`, `## Entrega` with `**Objetivo:**` (one sentence) and
`**Pronto quando:**`, the assignee, the requester and the type, and not started owes nothing of the
body; merged, deployed and done owe the summary, and `## Fechamento` with 1 to 3 items when the card
has a pull request. No command prints its skeleton; a card is moved to the layout above only by a
rewrite the developer asked for.

The first line of the card tells the two apart. A card created before `since` whose first line is
`## Resumo` is held to the layout above and to nothing of this section: it owes no `**Objetivo:**`
and no `## Fechamento`, and each of them is the finding `old-layout` there. A `## Resumo` further
down the card, below a note or inside the words of who asked, moves nothing: the card keeps this
section's rules.

The first check of a card pins its request zone (the text from `## Pedido` to `## Entrega`, inside
the toggle or not, or the request toggle of a project) as a digest under the client's cache directory, never as text. A later
change is the finding `request-changed`: the zone is restored, not rewritten, unless who asked
changed it, and then `card_contract.py accept-request <ref>` pins the new text. The digest is taken
over the words of the request, with only their formatting dropped (bold, italics, colour): the text
inside a code fence, the target of every link and mention and the day of a date are kept. Of a mention
the name shown is not kept: it follows the page or the person the mention points at. Of a picture
or a file it keeps the caption and the address without its query string, whose signed part changes at
every read.

Of a page whose body the client could not read whole (the read is marked as truncated), the
properties are judged and nothing of the body is: no zone, label or toggle, and no request is pinned
or compared. One line on stderr says the body was too long to read whole; it is not a finding.

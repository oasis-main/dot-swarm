---
title: Keeping Live Files Short
nav_order: 9
---

# Keeping Live Files Short

`queue.md` and `state.md` are loaded at the start of every agent session. In a repository
that has been active for months they only grow: closed items stay in `queue.md`, old
handoff notes stay in `state.md`, and each item carries its full design narrative. One
long-lived division reached 300 KB in `queue.md`, which is more than most harness read
tools return in a single call. An agent that reads a truncated queue acts on a partial
picture and does not know it.

This page describes a file layout that keeps the live files small without losing
text, and the two commands that maintain it: `swarm detail` and `swarm prune`. The layout
also works with no tool at all, for agents that only edit the markdown files.

## The layout

```
.swarm/
  queue.md            live items only: header plus a few field lines each
  state.md            current fields plus one handoff note
  items/
    API-042.md        the narrative of one item
    media/API-042/    images and other files that belong to one item
  archive/
    INDEX.md          one row per archived item, with its work chain
    queue-2026.md     closed items, verbatim, by year of close
    state-2026.md     old state entries and handoff notes, verbatim
```

No session loads `items/` or `archive/` as a whole. An agent reads `queue.md`, picks one
item, and reads the one file for that item.

## Item files

`queue.md` keeps the header of each item and the lines an agent needs to choose work:

```markdown
- [ ] [API-042] [OPEN] Rate limit on the export endpoint
      priority: high | project: api-hardening
      next: load test at 200 requests a second, then set the limit
      chain: PR #118
      detail: .swarm/items/API-042.md
```

Everything else moves to `.swarm/items/API-042.md`: why the item exists, the design, the
steps, the evidence.

| Rule | Reason |
|---|---|
| The item file has no status line. | The header in `queue.md` is the only place a status lives, so two files cannot disagree. |
| The item file does not move when the item closes. | A path written in a pull request or a commit message stays correct. |
| A field in `queue.md` that needs more than four lines moves to the item file. | The queue stays near 300 bytes an item. |
| Two agents on two items edit two different files. | Merge conflicts in `queue.md` are limited to status changes. |

`swarm detail` does the move for every live item, or for the items named with `--ids`:

```bash
swarm detail --dry-run          # report what would move
swarm detail                    # move the narrative of each live item
swarm detail --ids API-042      # one item
```

The text moves verbatim. A field of five lines or more moves with it.

A plain search lists every live item with its line number, in any harness:

```bash
grep -n '^- \[.\] \[' .swarm/queue.md
```

## The work chain

The `chain:` line records where the work of an item can be found after the item is done.
Use one or more of these forms, separated by semicolons:

| Form | Meaning |
|---|---|
| `PR #118` | A pull request in this repository |
| `commit 3fa9c21` | A commit, when there was no pull request |
| `plan .swarm/EXPORT_LIMIT_PLAN.md` | A plan document |
| `log 2026-03-04T10:15:00Z` | A time-stamped entry in an operations log |

Write the `chain:` line when you close the item. `swarm done API-042 --chain "PR #118"`
writes it for you. Status text written by hand drifts: in
one repository 14 of 46 item headers were behind what git showed. A chain line lets the
next agent check the header against the pull request in one step.

## The archive

A closed item moves from `queue.md` to `archive/queue-<year>.md` seven days after its
close date. The move is verbatim. Old `state.md` entries and handoff notes move to
`archive/state-<year>.md` in the same way, so `state.md` keeps one entry and one handoff
note.

`archive/INDEX.md` has one row for each archived item:

```markdown
| id      | closed     | file          | status | title                             | chain   |
|---------|------------|---------------|--------|-----------------------------------|---------|
| API-042 | 2026-03-04 | queue-2026.md | DONE   | Rate limit on the export endpoint | PR #118 |
```

To find the history of a closed item, search `INDEX.md` for the id, then open the item
file and the pull request named in the chain column.

```bash
swarm prune --dry-run           # report what would move
swarm prune                     # move items closed 7 or more days ago
swarm prune --min-age-days 0    # move every closed item now
swarm prune --verify HEAD~1     # compare with the commit before the prune
```

`swarm prune` refuses to run while git reports uncommitted changes in a file it would
write, so every prune is one commit that can be reviewed and reverted. A second run
changes nothing.

`swarm prune --verify <git-ref>` runs three checks that make the move safe to trust:

1. Every non-blank line of the original files is present in the live files, the archive
   or an item file.
2. Every item id is present exactly once across `queue.md` and the archive.
3. The total byte count is not smaller than before.

Item ids are never reused. `swarm add` reads the archive and the item files as well as
`queue.md` before it gives out a number. If you add an item by hand, read the highest
number in `queue.md` and in `archive/INDEX.md` first.

## Held items

Some open items should not be picked up: a frozen project, or work that waits on a
decision. There are two ways to hold an item, and both can be used together:

- Write a status that starts with `HELD`, for example `[HELD · frozen until Q3]`.
- Move the item under a heading of your own, for example `## Held (project freeze)`.

A held item is open, is not listed by `swarm ready`, cannot be claimed, and is not
archived. To release it, change the status to `OPEN` and move the item back to Pending.

## Notes, discussion and media

An item file can carry three optional headings below the narrative. The headings are
exact, so a file search can find one kind of text across all items.

| Heading | Content |
|---|---|
| `## Notes` | Working notes: findings, measurements, open questions |
| `## Feedback` | A correction or a ruling from a person or a reviewer |
| `## Discussion` | An exchange about a decision that is not made yet |

Each entry under `## Feedback` or `## Discussion` starts with a line that says when, who
and where: `- 2026-03-03 · dana · PR #118`. Entries are added at the end, and nobody
edits the entry of another author. A ruling in `## Feedback` does not change the status:
whoever applies it changes the header in `queue.md`.

```bash
grep -l '^## Feedback' .swarm/items/*.md           # items that have feedback
grep -n -A20 '^## Feedback' .swarm/items/API-042.md
```

`swarm comment <ID> "<text>"` is the second way to discuss an item. It appends to
`.swarm/comments/<ID>.jsonl`, and each entry can be signed with the key of the agent.
Use the item file when plain text that any agent can read and search is enough. Use the
comment thread when you need proof of who wrote an entry. `swarm comments <ID>` prints
both: the sections of the item file first, then the signed thread. Neither file moves
when the item is archived.

Media for an item goes in `.swarm/items/media/<ID>/`, linked from the item file with a
relative path. Keep files small (a few megabytes at most) and store anything larger
outside the repository, with its location and a one-line description in the item file.
Do not commit a screenshot that shows a key, a token or a password.

## Size targets

| File | Target | Why |
|---|---|---|
| `queue.md` | under 60 KB | A typical harness read returns about 90 KB. The margin leaves room for growth between cleanups. |
| `state.md` | under 5 KB | The file is read first in every session. |
| One item file | under 60 KB | Same read limit. Split the item if its file grows past this. |

## What the CLI keeps

`queue.md` is edited by hand as well as by the CLI, so a CLI write changes only what the
command is about. `swarm claim`, `swarm done`, `swarm block` and the other write
commands keep:

- field lines the parser has no attribute for, such as `next:`, `chain:`, `detail:` or
  one of your own, with their continuation lines;
- status text the parser does not produce, such as `[MERGED PR #118 · not deployed]`,
  for as long as the command does not change the status of that item;
- the text above the first section, the text between a heading and its first item, and
  every section other than Active, Pending and Done.

A status that starts with `DONE`, or a checked box, reads as done. A status that starts
with `CANCELLED`, `SUPERSEDED`, `OBSOLETE`, `WONTFIX` or `DUPLICATE` reads as cancelled.
Any other unknown status reads as open.

One behaviour to know: a CLI write sorts the Pending section by priority. Items of the
same priority keep their order.

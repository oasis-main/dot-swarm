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

This page describes a file convention that keeps the live files small without losing
text. It has been used by hand on two production repositories.

!!! warning "Status: convention, not yet a `swarm` feature"
    The `swarm` CLI does not implement this layout yet. Read
    [Compatibility with the CLI](#compatibility-with-the-cli) before you adopt it in a
    repository where agents run `swarm` write commands.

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

Write the `chain:` line when you close the item. Status text written by hand drifts: in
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

Three checks make the move safe to trust:

1. Every non-blank line of the original files is present in the live files, the archive
   or an item file.
2. Every item id is present exactly once across `queue.md` and the archive.
3. The total byte count is not smaller than before.

Item ids are never reused. Before taking a new number, read the highest number in
`queue.md` and in `archive/INDEX.md`.

## Held items

Some open items should not be picked up: a frozen project, or work that waits on a
decision. Give them the status `HELD` and group them under one heading. A held item is
open, is not offered as ready work, and is not archived.

## Notes, discussion and media

- Notes belong in the item file. An optional `## Notes` heading separates working
  notes from the design narrative above it.
- Discussion and feedback belong in the comment thread of the item. `swarm comment
  <ID> "<text>"` appends to `.swarm/comments/<ID>.jsonl`, and `swarm comments <ID>` prints
  the thread. The thread is append-only and can be signed, so it does not conflict when
  two agents write at once.
- Media for an item goes in `.swarm/items/media/<ID>/`, linked from the item file
  with a relative path. Keep files small (a few megabytes at most) and store anything
  larger outside the repository, with its location and a one-line description in the
  item file. Do not commit a screenshot that shows a key, a token or a password.

## Size targets

| File | Target | Why |
|---|---|---|
| `queue.md` | under 60 KB | A typical harness read returns about 90 KB. The margin leaves room for growth between cleanups. |
| `state.md` | under 5 KB | The file is read first in every session. |
| One item file | under 60 KB | Same read limit. Split the item if its file grows past this. |

## Compatibility with the CLI

Until the CLI supports this layout, three behaviours matter:

1. **`swarm` write commands drop the new field lines.** `swarm claim`, `swarm done` and
   the other commands that rewrite `queue.md` keep only the fields the parser knows
   (`priority`, `project`, `notes`, `depends`, `supersedes`, `duplicates`, `refs`,
   `proof`, `inspect_fails`, `max_retries`). The lines `next:`, `chain:` and `detail:`
   are removed on the next rewrite, and so are extra headings such as a held section.
2. **`swarm add` does not look in the archive.** The next item number comes from
   `queue.md` only, so a number that was archived can be given out again.
3. **The Done section is described as permanent.** [Architecture](ARCHITECTURE.md) says
   done items are never deleted. The archive keeps that promise in a different file.

If your agents use `swarm` write commands, you can still adopt the layout with fields
the parser keeps: put the item file path in `refs:`, the work chain in `proof:`, and the
next step in `notes:`. Do not archive closed items until `swarm add` reads the index.

If your agents edit the markdown directly, the layout works as described.

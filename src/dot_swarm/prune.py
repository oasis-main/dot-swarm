"""Keep the live `.swarm` files short: item files and the archive.

Used by ``swarm prune`` and ``swarm detail``. The convention is described in
``docs/LIVE_FILES.md``.

``prune`` moves each closed item of ``queue.md`` to ``archive/queue-<year>.md``
and each old block of ``state.md`` to ``archive/state-<year>.md``. The text
moves verbatim. ``archive/INDEX.md`` is then written again from the archive
files. A second run changes nothing.

``detail`` moves the narrative of each live item verbatim to
``items/<id>.md``. The header and the ``priority:``, ``next:``, ``blocked:``
and ``chain:`` lines stay in ``queue.md``.

Both refuse to run when git reports a change in a file they would write, so
that every move is one reviewable commit. ``verify`` compares the files with
a git ref and reports any line or id that was lost.

This module works on text, not on WorkItem objects: it has to keep text the
queue parser does not understand. Standard library only.
"""
import argparse
import datetime
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ITEM_RE = re.compile(r"^- \[(.)\] \[([A-Za-z][A-Za-z0-9]*-[A-Za-z0-9]+(?:/\d+)*)\](.*)$")
STATUS_RE = re.compile(r"^\s*\[([^\]]*)\]")
DATE_RE = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
CLOSED_WORDS = ("DONE", "SUPERSEDED", "CANCELLED", "CANCELED", "WONTFIX", "DUPLICATE", "OBSOLETE")

STATE_LABEL_RE = re.compile(r"^\*\*([^*]+)\*\*")
STATE_KEEP_FIELDS = ("Current focus", "Active items", "Blockers", "Ready for pickup")
STATE_ENTRY_RE = re.compile(
    r"^(Last touched|Previously touched|Touched before that|Previously|Previous focus|20\d\d-\d\d-\d\d)")

QUEUE_ARCHIVE_HEAD = (
    "# Queue archive {year}\n\n"
    "Closed items. `swarm prune` moved each item verbatim from `.swarm/queue.md`.\n"
    "No session loads this file. Find an item id in `INDEX.md`.\n\n")
MAX_FIELD_LINES = 4
KEEP_FIELD_RE = re.compile(r"^(priority|next|blocked|chain|detail):")
ITEM_FILE_HEAD = (
    "# {id}: {title}\n\n"
    "The status of this item is in `.swarm/queue.md`. After the close, the status is in\n"
    "`.swarm/archive/INDEX.md`. This file has no status line.\n\n")
STATE_ARCHIVE_HEAD = (
    "# State archive {year}\n\n"
    "Old state entries and handoff notes. `swarm prune` moved each block verbatim\n"
    "from `.swarm/state.md`. No session loads this file.\n\n")


class PruneError(Exception):
    """A condition that stops the run before the script writes a file."""


# ---------------------------------------------------------------- parsing

def split_ids(compound):
    """'API-052/053' -> ['API-052', 'API-053']."""
    code, _, rest = compound.partition("-")
    return [f"{code}-{n}" for n in rest.split("/")]


def newest_date(text):
    dates = []
    for y, m, d in DATE_RE.findall(text):
        try:
            dates.append(datetime.date(int(y), int(m), int(d)))
        except ValueError:
            pass
    return max(dates) if dates else None


class Item:
    def __init__(self, lines):
        self.lines = lines
        m = ITEM_RE.match(lines[0])
        self.box, self.compound, rest = m.group(1), m.group(2), m.group(3)
        self.ids = split_ids(self.compound)
        sm = STATUS_RE.match(rest)
        self.status = sm.group(1).strip() if sm else ""
        self.title = (rest[sm.end():] if sm else rest).strip()
        self.date = newest_date(lines[0]) or newest_date("".join(lines))

    @property
    def text(self):
        return "".join(self.lines)

    @property
    def closed(self):
        if self.box.lower() == "x":
            return True
        return self.status.upper().startswith(CLOSED_WORDS)

    @property
    def has_chain(self):
        return any(l.strip().startswith("chain:") for l in self.lines[1:])


def parse_queue(text):
    """Split queue text into segments. Each segment is ('text', lines) or ('item', Item).
    The segments joined in order give the input text again, byte for byte."""
    segments, cur, kind, fence = [], [], "text", False

    def flush():
        nonlocal cur
        if cur:
            segments.append((kind, Item(cur) if kind == "item" else cur))
        cur = []

    for line in text.splitlines(keepends=True):
        if FENCE_RE.match(line):
            fence = not fence
            cur.append(line)
            continue
        if not fence:
            if ITEM_RE.match(line):
                flush()
                kind = "item"
            elif kind == "item" and (line.startswith("#") or line.startswith("<!--")
                                     or line.rstrip() == "---"):
                flush()
                kind = "text"
        cur.append(line)
    flush()
    return segments


def parse_state(text):
    """Split state text into ('keep'|'old', lines) segments, in order, lossless."""
    lines = text.splitlines(keepends=True)
    # 1. cut into blocks
    blocks, cur, fence, in_sections = [], [], False, False
    cur_kind = "title"

    def flush():
        nonlocal cur
        if cur:
            blocks.append((cur_kind, cur))
        cur = []

    for line in lines:
        if FENCE_RE.match(line):
            fence = not fence
            cur.append(line)
            continue
        if not fence:
            if line.startswith("## "):
                flush()
                in_sections = True
                cur_kind = "section"
            elif not in_sections:
                m = STATE_LABEL_RE.match(line)
                if m:
                    label = m.group(1).strip()
                    if label in STATE_KEEP_FIELDS:
                        flush()
                        cur_kind = "field:" + label
                    elif STATE_ENTRY_RE.match(label):
                        flush()
                        cur_kind = "entry:" + label
        cur.append(line)
    flush()

    # 2. decide
    out, seen_fields, seen_last, seen_handoff = [], set(), False, False
    for kind, blines in blocks:
        keep = True
        if kind.startswith("field:"):
            keep = kind not in seen_fields
            seen_fields.add(kind)
        elif kind.startswith("entry:"):
            keep = kind == "entry:Last touched" and not seen_last
            seen_last = seen_last or keep
        elif kind == "section":
            head = blines[0].strip()
            if re.search(r"handoff", head, re.I):
                current = (re.match(r"## Handoff Note\b", head)
                           and not re.search(r"archived|previous", head, re.I))
                keep = bool(current) and not seen_handoff
                seen_handoff = seen_handoff or keep
        out.append(("keep" if keep else "old", blines))
    return out


# ---------------------------------------------------------------- git

def git(cwd, *args):
    try:
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True,
                              text=True, encoding="utf-8")
    except FileNotFoundError:
        raise PruneError("the git program was not found; prune and detail need git") from None


def dirty_paths(swarm, paths):
    r = git(swarm, "status", "--porcelain", "--untracked-files=all", "--", *[str(p) for p in paths])
    if r.returncode != 0:
        raise PruneError(f"git status failed in {swarm}: {r.stderr.strip()}")
    return [l for l in r.stdout.splitlines() if l.strip()]


# ---------------------------------------------------------------- archive

def archive_items(swarm):
    """All items in archive/queue-*.md as (file name, Item)."""
    found = []
    adir = swarm / "archive"
    if adir.is_dir():
        for f in sorted(adir.glob("queue-*.md")):
            for kind, seg in parse_queue(f.read_text(encoding="utf-8")):
                if kind == "item":
                    found.append((f.name, seg))
    return found


def id_key(item_id):
    """Sort key: (code, number). A hash id such as 'sw-a1b2' has the number -1."""
    code, _, num = item_id.partition("-")
    return (code, int(num) if num.isdigit() else -1, num)


def item_file_name(compound):
    return compound.replace("/", "_") + ".md"


def split_item(item):
    """Split the body of an item. Returns (kept, moved, tail, indent).
    kept: the field lines that stay in queue.md (priority, next, blocked, chain, detail).
    moved: all other body lines. tail: the blank lines at the end of the item."""
    body, tail = list(item.lines[1:]), []
    while body and not body[-1].strip():
        tail.insert(0, body.pop())
    indents, fence = [], False
    for line in body:
        if FENCE_RE.match(line):
            fence = not fence
        elif not fence and line.strip():
            indents.append(len(line) - len(line.lstrip()))
    base = min(indents) if indents else 6
    runs, keeping, fence = [], False, False      # runs: [keep?, lines], in order

    def add(keep, line, new_run=False):
        if new_run or not runs or runs[-1][0] != keep:
            runs.append([keep, []])
        runs[-1][1].append(line)

    for line in body:
        if FENCE_RE.match(line):
            fence, keeping = not fence, False
            add(False, line)
            continue
        if fence:
            add(False, line)
            continue
        new_run = False
        if not line.strip():
            keeping = False
        elif len(line) - len(line.lstrip()) <= base:
            keeping = bool(KEEP_FIELD_RE.match(line.strip()))
            new_run = keeping
        add(keeping, line, new_run)
    kept, moved = [], []
    for keep, lines in runs:
        # a field that is longer than MAX_FIELD_LINES is narrative: the field moves too
        (kept if keep and len(lines) <= MAX_FIELD_LINES else moved).extend(lines)
    return kept, moved, tail, base


def chain_of(it, swarm):
    """The work chain of an item for the index: the `chain:` line, or what the text shows."""
    text = it.text
    detail = swarm / "items" / item_file_name(it.compound)
    if detail.exists():
        text += detail.read_text(encoding="utf-8")
    lines = text.splitlines()
    chain = None
    for n, line in enumerate(lines):
        if line.strip().startswith("chain:"):
            indent = len(line) - len(line.lstrip())
            parts = [line.strip()[6:].strip()]
            for more in lines[n + 1:]:
                if more.strip() and len(more) - len(more.lstrip()) > indent:
                    parts.append(more.strip())
                else:
                    break
            chain = " ".join(parts)
            break
    if chain is None:
        prs = sorted(set(re.findall(r"PR #(\d+)", text)), key=int)
        plans = sorted(set(re.findall(r"\.swarm/[A-Za-z0-9_.\-]+\.md", text))
                       - {".swarm/queue.md", ".swarm/state.md"})
        bits = [f"PR #{p}" for p in prs] + [f"plan {p}" for p in plans]
        chain = ("from the item text: " + "; ".join(bits)) if bits else "none recorded"
    if detail.exists():
        chain += f"; detail .swarm/items/{detail.name}"
    chain = chain.replace("|", "/")
    return chain if len(chain) <= 300 else chain[:297] + "..."


def build_index(entries, swarm):
    """entries: list of (file name, Item). Returns INDEX.md text."""
    rows, newest = [], {}
    for fname, it in entries:
        for i in it.ids:
            rows.append((id_key(i), i, fname, it))
            code, num, _ = id_key(i)
            if num >= 0:
                newest[code] = max(newest.get(code, 0), num)
    rows.sort(key=lambda r: r[0])
    out = ["# Archive index\n", "\n",
           "`swarm prune` writes this file. Do not edit this file by hand.\n",
           "Each row is one archived item id. No session loads the archive files.\n", "\n"]
    if newest:
        out.append("Newest archived number for each code: "
                   + ", ".join(f"{c}-{n:03d}" for c, n in sorted(newest.items())) + "\n\n")
    out.append("For the commits of an item, run `git log --grep='<id in lower case>'`.\n\n")
    out += ["| id | closed | file | status | title | chain |\n", "|---|---|---|---|---|---|\n"]
    for _, i, fname, it in rows:
        status = (it.status.split("·")[0].strip() or ("DONE" if it.box.lower() == "x" else ""))[:40]
        title = it.title.replace("|", "/")
        title = title if len(title) <= 100 else title[:97] + "..."
        out.append(f"| {i} | {it.date or 'undated'} | {fname} | {status.replace('|', '/')} | {title} "
                   f"| {chain_of(it, swarm)} |\n")
    return "".join(out)


def ensure_blank_end(text):
    if not text.endswith("\n"):
        text += "\n"
    return text if text.endswith("\n\n") else text + "\n"


# ---------------------------------------------------------------- prune

def plan_prune(swarm, min_age_days, today, do_queue=True, do_state=True):
    """Compute every file change. Returns (writes: {Path: text}, report: dict)."""
    writes, appends = {}, {}
    report = {"moved": [], "kept_closed": [], "no_chain": [], "state_blocks": 0, "sizes": {}}

    queue = swarm / "queue.md"
    if do_queue and queue.exists():
        original = queue.read_text(encoding="utf-8")
        segments = parse_queue(original)
        assert "".join(s.text if k == "item" else "".join(s) for k, s in segments) == original
        archived = {}
        for fname, it in archive_items(swarm):
            for i in it.ids:
                archived[i] = fname
        live_ids = Counter(i for k, s in segments if k == "item" for i in s.ids)
        dup = sorted(i for i, n in live_ids.items() if n > 1)
        if dup:
            raise PruneError("queue.md has the same id in more than one item: " + ", ".join(dup))
        live = []
        for kind, seg in segments:
            if kind != "item" or not seg.closed:
                live.append(seg.text if kind == "item" else "".join(seg))
                continue
            age_ok = seg.date is None or (today - seg.date).days >= min_age_days
            if not age_ok:
                report["kept_closed"].append(seg.compound)
                live.append(seg.text)
                continue
            clash = [i for i in seg.ids if i in archived]
            if clash:
                raise PruneError(f"{', '.join(clash)} is closed in queue.md and is also in "
                                 f"archive/{archived[clash[0]]}. Correct this by hand.")
            year = seg.date.year if seg.date else "undated"
            appends.setdefault(("queue", year), []).append(ensure_blank_end(seg.text))
            report["moved"].append(seg.compound)
            if not seg.has_chain:
                report["no_chain"].append(seg.compound)
        if report["moved"]:
            writes[queue] = "".join(live)

    state = swarm / "state.md"
    if do_state and state.exists():
        original = state.read_text(encoding="utf-8")
        blocks = parse_state(original)
        assert "".join("".join(b) for _, b in blocks) == original
        old = [b for k, b in blocks if k == "old"]
        if old:
            for b in old:
                text = "".join(b)
                d = newest_date(b[0]) or newest_date(text)
                appends.setdefault(("state", d.year if d else "undated"), []).append(ensure_blank_end(text))
            writes[state] = "".join("".join(b) for k, b in blocks if k == "keep")
            report["state_blocks"] = len(old)

    adir = swarm / "archive"
    for (kind, year), texts in appends.items():
        path = adir / f"{kind}-{year}.md"
        head = QUEUE_ARCHIVE_HEAD if kind == "queue" else STATE_ARCHIVE_HEAD
        base = ensure_blank_end(path.read_text(encoding="utf-8")) if path.exists() else head.format(year=year)
        writes[path] = base + "".join(texts)

    if any(p.name.startswith("queue-") for p in writes) or (adir / "INDEX.md").exists():
        entries = []
        files = {p.name: p for p in adir.glob("queue-*.md")} if adir.is_dir() else {}
        for p in writes:
            if p.parent == adir and p.name.startswith("queue-"):
                files[p.name] = p
        for name in sorted(files):
            text = writes.get(files[name]) or files[name].read_text(encoding="utf-8")
            entries += [(name, s) for k, s in parse_queue(text) if k == "item"]
        index_text = build_index(entries, swarm)
        index = adir / "INDEX.md"
        if not index.exists() or index.read_text(encoding="utf-8") != index_text:
            writes[index] = index_text
    return writes, report


def cmd_prune(args):
    swarm = Path(args.swarm).resolve()
    if not swarm.is_dir():
        raise PruneError(f"{swarm} is not a directory")
    today = datetime.date.fromisoformat(args.today) if args.today else datetime.date.today()
    before = sizes(swarm)
    writes, report = plan_prune(swarm, args.min_age_days, today,
                                do_queue=not args.state_only, do_state=not args.queue_only)
    if writes:
        dirty = dirty_paths(swarm, sorted(writes))
        if dirty and not args.dry_run:
            raise PruneError("git reports changes in files that this run would write. "
                             "Commit or restore these files first:\n  " + "\n  ".join(dirty))
        if dirty:
            print("WARNING: a real run would refuse. Git reports changes:\n  " + "\n  ".join(dirty))
    if not args.dry_run:
        for path, text in writes.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(text, encoding="utf-8", newline="\n")
            os.replace(tmp, path)
    mode = "DRY RUN, no file written" if args.dry_run else "done"
    print(f"swarm prune: {mode} ({swarm})")
    print(f"queue items moved: {len(report['moved'])}")
    if report["moved"]:
        print("  " + " ".join(report["moved"]))
    if report["kept_closed"]:
        print(f"closed items kept (closed fewer than {args.min_age_days} days ago): "
              + " ".join(report["kept_closed"]))
    if report["no_chain"]:
        print(f"moved items with no `chain:` line: {len(report['no_chain'])}")
    print(f"state blocks moved: {report['state_blocks']}")
    after = sizes(swarm) if not args.dry_run else {
        n: len(writes.get(swarm / n, (swarm / n).read_text(encoding="utf-8") if (swarm / n).exists() else "").encode())
        for n in ("state.md", "queue.md")}
    for name in ("state.md", "queue.md"):
        if name in before:
            print(f"{name}: {before[name]} -> {after.get(name, before[name])} bytes")
    return 0


# ---------------------------------------------------------------- verify

def sizes(swarm):
    return {n: (swarm / n).stat().st_size for n in ("state.md", "queue.md", "context.md")
            if (swarm / n).exists()}


def cmd_verify(args):
    swarm = Path(args.swarm).resolve()
    r = git(swarm, "rev-parse", "--show-toplevel")
    if r.returncode != 0:
        raise PruneError(f"{swarm} is not in a git repository")
    top = r.stdout.strip()
    if git(swarm, "rev-parse", "--verify", "--quiet", f"{args.base}^{{commit}}").returncode != 0:
        raise PruneError(f"{args.base} is not a commit in this repository")
    rel = os.path.relpath(swarm, top).replace(os.sep, "/")
    ok = True
    for name in ("queue.md", "state.md"):
        r = git(swarm, "show", f"{args.base}:{rel}/{name}")
        if r.returncode != 0:
            print(f"{name}: not in {args.base}, skipped")
            continue
        original = r.stdout
        kind = name.split(".")[0]
        live = (swarm / name).read_text(encoding="utf-8")
        arch = "".join(p.read_text(encoding="utf-8") for p in sorted((swarm / "archive").glob(f"{kind}-*.md")))
        if kind == "queue":
            arch += "".join(p.read_text(encoding="utf-8") for p in sorted((swarm / "items").glob("*.md")))
        have = Counter((live + ("" if live.endswith("\n") else "\n") + arch).splitlines())
        need = Counter(l for l in original.splitlines() if l.strip())
        missing = [(l, n - have[l]) for l, n in need.items() if have[l] < n]
        ob, lb, ab = len(original.encode()), len(live.encode()), len(arch.encode())
        print(f"{name}: original {ob} bytes; live {lb} + archive {ab} = {lb + ab} bytes "
              f"({'OK' if lb + ab >= ob else 'FAIL: fewer bytes'})")
        print(f"{name}: lines of the original that are not in live + archive: {len(missing)}")
        for l, n in missing[:10]:
            print(f"  missing x{n}: {l[:120]}")
        ok = ok and not missing and lb + ab >= ob
        if name == "queue.md":
            orig_ids = Counter(i for k, s in parse_queue(original) if k == "item" for i in s.ids)
            now_ids = Counter(i for k, s in parse_queue(live) if k == "item" for i in s.ids)
            for _, it in archive_items(swarm):
                now_ids.update(it.ids)
            bad = sorted(i for i in orig_ids if now_ids[i] != 1)
            print(f"queue.md: {len(orig_ids)} ids in the original; ids not present exactly once now: {len(bad)}")
            if bad:
                print("  " + " ".join(f"{i}(x{now_ids[i]})" for i in bad))
            ok = ok and not bad
    print("VERIFY " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def cmd_next_id(args):
    swarm = Path(args.swarm).resolve()
    nums = [0]
    items = [s for k, s in parse_queue((swarm / "queue.md").read_text(encoding="utf-8")) if k == "item"]
    items += [it for _, it in archive_items(swarm)]
    for it in items:
        nums += [id_key(i)[1] for i in it.ids if id_key(i)[0] == args.code]
    print(f"{args.code}-{max(nums) + 1:03d}")
    return 0


def plan_detail(swarm, only, skip):
    """Move the narrative of each live item to .swarm/items/<id>.md. Returns (writes, ids)."""
    queue = swarm / "queue.md"
    original = queue.read_text(encoding="utf-8")
    writes, moved_ids, live = {}, [], []
    for kind, seg in parse_queue(original):
        if kind != "item":
            live.append("".join(seg))
            continue
        kept, moved, tail, base = split_item(seg)
        ids = set(seg.ids) | {seg.compound}
        selected = (not only or ids & only) and not ids & skip
        if not selected or not any(l.strip() for l in moved):
            live.append(seg.text)
            continue
        name = item_file_name(seg.compound)
        path = swarm / "items" / name
        head = (ensure_blank_end(path.read_text(encoding="utf-8")) if path.exists()
                else ITEM_FILE_HEAD.format(id=seg.compound, title=seg.title))
        body = "".join(moved)
        writes[path] = head + (body if body.endswith("\n") else body + "\n")
        if not any(l.strip().startswith("detail:") for l in kept):
            kept.append(" " * base + f"detail: .swarm/items/{name}\n")
        header = seg.lines[0] if seg.lines[0].endswith("\n") else seg.lines[0] + "\n"
        live.append(header + "".join(kept) + "".join(tail))
        moved_ids.append(seg.compound)
    if moved_ids:
        writes[queue] = "".join(live)
    return writes, moved_ids


def write_all(swarm, writes, dry_run):
    if writes:
        dirty = dirty_paths(swarm, sorted(writes))
        if dirty and not dry_run:
            raise PruneError("git reports changes in files that this run would write. "
                             "Commit or restore these files first:\n  " + "\n  ".join(dirty))
        if dirty:
            print("WARNING: a real run would refuse. Git reports changes:\n  " + "\n  ".join(dirty))
    if not dry_run:
        for path, text in writes.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(text, encoding="utf-8", newline="\n")
            os.replace(tmp, path)


def cmd_detail(args):
    swarm = Path(args.swarm).resolve()
    only = set(filter(None, (args.ids or "").split(",")))
    skip = set(filter(None, (args.skip_ids or "").split(",")))
    before = (swarm / "queue.md").stat().st_size
    writes, ids = plan_detail(swarm, only, skip)
    write_all(swarm, writes, args.dry_run)
    mode = "DRY RUN, no file written" if args.dry_run else "done"
    print(f"swarm detail: {mode} ({swarm})")
    print(f"items with text moved to .swarm/items/: {len(ids)}")
    if ids:
        print("  " + " ".join(ids))
    after = len(writes.get(swarm / "queue.md", "").encode()) if ids else before
    print(f"queue.md: {before} -> {after} bytes")
    return 0


def cmd_list(args):
    """One line for each live item. Use this in place of a full read of queue.md."""
    swarm = Path(args.swarm).resolve()
    for kind, it in parse_queue((swarm / "queue.md").read_text(encoding="utf-8")):
        if kind == "item":
            status = it.status if len(it.status) <= 70 else it.status[:67] + "..."
            title = it.title if len(it.title) <= 90 else it.title[:87] + "..."
            print(f"[{it.box}] {it.compound} [{status}] {title}")
    return 0


def cmd_sizes(args):
    swarm = Path(args.swarm).resolve()
    total = 0
    for name, n in sizes(swarm).items():
        print(f"{name}: {n} bytes")
        total += n
    print(f"total: {total} bytes")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prune")
    p.add_argument("--swarm", required=True)
    p.add_argument("--min-age-days", type=int, default=7)
    p.add_argument("--today", help="YYYY-MM-DD; default is the system date")
    p.add_argument("--dry-run", action="store_true")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--queue-only", action="store_true")
    g.add_argument("--state-only", action="store_true")
    p.set_defaults(fn=cmd_prune)
    p = sub.add_parser("verify")
    p.add_argument("--swarm", required=True)
    p.add_argument("--base", required=True, help="git ref that has the files before the prune")
    p.set_defaults(fn=cmd_verify)
    p = sub.add_parser("next-id")
    p.add_argument("--swarm", required=True)
    p.add_argument("code")
    p.set_defaults(fn=cmd_next_id)
    p = sub.add_parser("detail")
    p.add_argument("--swarm", required=True)
    p.add_argument("--ids", help="comma list; default is each live item")
    p.add_argument("--skip-ids", help="comma list of ids that stay as they are")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(fn=cmd_detail)
    p = sub.add_parser("list")
    p.add_argument("--swarm", required=True)
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser("sizes")
    p.add_argument("--swarm", required=True)
    p.set_defaults(fn=cmd_sizes)
    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except PruneError as e:
        print(f"swarm prune: REFUSED: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

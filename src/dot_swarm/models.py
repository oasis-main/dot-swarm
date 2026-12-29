"""dot_swarm data models.

All models are plain dataclasses — no ORM, no database. State lives on disk as markdown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path


def utcnow() -> datetime:
    """Naive UTC datetime — replacement for the deprecated stdlib `datetime.utcnow()`.

    Returns a naive datetime (tzinfo stripped) so it stays comparable with the
    naive datetimes parsed back from `state.md` / `claims/` markdown timestamps.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ItemState(str, Enum):
    OPEN = "OPEN"
    CLAIMED = "CLAIMED"
    PARTIAL = "PARTIAL"
    COMPETING = "COMPETING"
    REVIEW = "REVIEW"
    BLOCKED = "BLOCKED"
    DONE = "DONE"
    CANCELLED = "CANCELLED"
    HELD = "HELD"              # open, deliberately not offered as ready work


# Words that open a free-form stamp and mean "closed". A stamp such as
# "SUPERSEDED · by API-050" has no state of its own in ItemState, so it maps
# to CANCELLED; the stamp text itself is kept verbatim (WorkItem.stamp_raw).
CLOSED_STAMP_WORDS = ("CANCELLED", "CANCELED", "SUPERSEDED", "WONTFIX", "DUPLICATE", "OBSOLETE")


# A division code is the prefix of a sequential item ID (CLD in CLD-042). It
# must not contain "-" or "_", or the ID no longer matches WorkItem.ITEM_RE.
DIVISION_CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")

# Column where a multi-line notes value continues: 6-space field indent
# plus "notes: ". Deeper-indented lines after a notes field are its text.
NOTES_CONTINUATION_INDENT = " " * 13


class Priority(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


PRIORITY_ORDER = {Priority.CRITICAL: 0, Priority.HIGH: 1, Priority.MEDIUM: 2, Priority.LOW: 3}


@dataclass
class WorkItem:
    """A single entry in a queue.md file."""

    id: str                              # e.g. "ORG-002", "CLD-042"
    state: ItemState = ItemState.OPEN
    description: str = ""
    priority: Priority = Priority.MEDIUM
    project: str = "misc"
    notes: str = ""
    claimed_by: str | None = None
    claimed_at: datetime | None = None
    done_at: datetime | None = None
    refs: list[str] = field(default_factory=list)
    depends: list[str] = field(default_factory=list)
    supersedes: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    proof: str = ""              # worker-supplied evidence for Inspector verification
    inspect_fails: int = 0      # times Inspector has rejected this item
    max_retries: int = 0        # 0 = use role default; >0 overrides at task level
    # Transient (resolution-time only — not persisted in queue.md):
    competitors: list["Claim"] = field(default_factory=list)
    # Verbatim source of the item as it stood in queue.md, and what the parser
    # read from it. to_line() uses these to rewrite only what changed, so a
    # field, a status text or a continuation line that the parser does not
    # know survives a rewrite (see docs/LIVE_FILES.md).
    raw: str = field(default="", compare=False, repr=False)
    stamp_raw: str = field(default="", compare=False, repr=False)
    _spans: dict = field(default_factory=dict, compare=False, repr=False)
    _snapshot: tuple | None = field(default=None, compare=False, repr=False)

    # Regex patterns for parsing queue.md lines
    # Matches uppercase-prefix IDs like ORG-002 or hash IDs like sw-a1b2.
    ITEM_RE = re.compile(
        r"^- \[(?P<checkbox>.)\] "
        r"\[(?P<id>[A-Za-z][A-Za-z0-9]*-[A-Za-z0-9]+)\] "
        r"\[(?P<stamp>[^\]]+)\] "
        r"(?P<description>.+)$"
    )
    CLAIM_STAMP_RE = re.compile(
        r"(?P<state>CLAIMED|COMPETING|REVIEW) · (?P<agent>[^ ·]+) · (?P<ts>[0-9T:Z-]+)"
        r"(?: · (?P<modifier>PARTIAL))?"
    )
    DONE_STAMP_RE = re.compile(r"DONE · (?P<ts>[0-9T:Z-]+)")
    BLOCKED_STAMP_RE = re.compile(r"BLOCKED · (?P<reason>.+)")

    FIELD_RE = re.compile(
        r"^\s+(?P<key>priority|project|notes|depends|supersedes|duplicates|refs|proof|inspect_fails|max_retries): (?P<value>.+)$"
    )

    @classmethod
    def parse_line(cls, line: str) -> "WorkItem | None":
        """Parse a single queue.md item line into a WorkItem. Returns None if not an item."""
        m = cls.ITEM_RE.match(line.rstrip())
        if not m:
            return None

        item = cls(id=m.group("id"), description=m.group("description").strip())
        stamp = m.group("stamp").strip()
        item.stamp_raw = stamp
        word = re.split(r"[ ·:]", stamp, maxsplit=1)[0].upper()

        if stamp == "OPEN":
            item.state = ItemState.OPEN
        elif cm := cls.CLAIM_STAMP_RE.match(stamp):
            item.claimed_by = cm.group("agent")
            item.claimed_at = _parse_ts(cm.group("ts"))
            st = cm.group("state")
            if cm.group("modifier") == "PARTIAL":
                item.state = ItemState.PARTIAL
            else:
                item.state = ItemState(st)
        elif dm := cls.DONE_STAMP_RE.match(stamp):
            item.done_at = _parse_ts(dm.group("ts"))
            item.state = ItemState.DONE
        elif bm := cls.BLOCKED_STAMP_RE.match(stamp):
            item.state = ItemState.BLOCKED
            item.notes = f"BLOCKED: {bm.group('reason')}"
        elif stamp == "CANCELLED":
            item.state = ItemState.CANCELLED
        # Free-form stamps: "[DONE · agent 2026-03-04 · PR #118]",
        # "[HELD · frozen project]", "[MERGED PR #66 · not applied]". The
        # first word decides the state; the text is kept in stamp_raw.
        elif word == "DONE":
            item.state = ItemState.DONE
        elif word in CLOSED_STAMP_WORDS:
            item.state = ItemState.CANCELLED
        elif word == "HELD":
            item.state = ItemState.HELD
        elif m.group("checkbox") in "xX":
            item.state = ItemState.DONE

        return item

    # ----- lossless rewrite -------------------------------------------------

    def public_dict(self) -> dict:
        """The item as a plain dict, without the parser's bookkeeping."""
        hidden = ("raw", "stamp_raw", "_spans", "_snapshot")
        return {k: v for k, v in self.__dict__.items() if k not in hidden}

    def _status_key(self) -> tuple:
        return (self.state, self.claimed_by, self.claimed_at, self.done_at)

    def _field_values(self) -> dict:
        return {
            "priority": (self.priority, self.project),
            "notes": self.notes,
            "depends": tuple(self.depends),
            "supersedes": tuple(self.supersedes),
            "duplicates": tuple(self.duplicates),
            "refs": tuple(self.refs),
            "proof": self.proof,
            "inspect_fails": self.inspect_fails,
            "max_retries": self.max_retries,
        }

    def remember_source(self, raw_lines: list[str], spans: dict) -> None:
        """Record the verbatim source of this item (called by the queue parser)."""
        while raw_lines and not raw_lines[-1].strip():
            raw_lines = raw_lines[:-1]
        self.raw = "\n".join(raw_lines)
        self._spans = dict(spans)
        self._snapshot = (self._status_key(), self.description, self._field_values())

    def _extra_field_span(self, lines: list[str], key: str) -> tuple[int, int] | None:
        """(start, end) of the lines of an unknown field: its line plus the
        deeper-indented lines that continue it. Lines that belong to a known
        field (a wrapped notes value may start with "chain: ...") are skipped.
        """
        taken = {n for a, b in self._spans.values() for n in range(a, b)}
        indents = [len(ln) - len(ln.lstrip()) for ln in lines[1:] if ln.strip() and ln[:1] == " "]
        field_indent = min(indents, default=6)
        prefix = f"{key}:"
        for n in range(1, len(lines)):
            ln = lines[n]
            if n in taken or len(ln) - len(ln.lstrip()) != field_indent:
                continue
            if not ln.strip().startswith(prefix):
                continue
            end = n + 1
            while (end < len(lines) and end not in taken and lines[end].strip()
                   and len(lines[end]) - len(lines[end].lstrip()) > field_indent):
                end += 1
            return n, end
        return None

    def extra_field(self, key: str) -> str:
        """Value of a field line the parser has no attribute for (chain, detail, next...)."""
        lines = self.raw.split("\n")
        span = self._extra_field_span(lines, key)
        if span is None:
            return ""
        text = " ".join(ln.strip() for ln in lines[span[0]:span[1]])
        return text[len(key) + 1:].strip()

    def set_extra_field(self, key: str, value: str) -> None:
        """Write a field line the parser has no attribute for (chain, detail, next...).

        Replaces the field (with its continuation lines) when the item has
        one, else adds it after the last known field line. An empty value
        removes the field. Works on an item that was read from queue.md
        (every item the queue functions return).
        """
        if not self.raw or self._snapshot is None:
            raise ValueError(
                f"{self.id}: set_extra_field needs an item that was read from queue.md"
            )
        lines = self.raw.split("\n")
        new = [f"      {key}: {value}"] if value else []
        span = self._extra_field_span(lines, key)
        if span is None:
            at = max([end for _, end in self._spans.values()] + [1])
            span = (at, at)
        start, end = span
        lines[start:end] = new
        delta = len(new) - (end - start)
        # Known spans never overlap the field: each one is before it or after it.
        self._spans = {k: (a + delta, b + delta) if a >= end else (a, b)
                       for k, (a, b) in self._spans.items()}
        self.raw = "\n".join(lines)

    @property
    def chain(self) -> str:
        """Where the work of the item can be found: PR, commit, plan, log entry."""
        return self.extra_field("chain")

    @property
    def detail(self) -> str:
        """Path of the item file that holds the narrative."""
        return self.extra_field("detail")

    def _render_field(self, key: str) -> list[str]:
        """Canonical line(s) for one known field; [] when the field is empty."""
        ind = "      "
        if key == "priority":
            if "project" in self._spans:
                return [f"{ind}priority: {self.priority.value}"]
            return [f"{ind}priority: {self.priority.value} | project: {self.project}"]
        if key == "project":
            return [f"{ind}project: {self.project}"]
        if key == "notes":
            if not self.notes:
                return []
            body = [ln.strip() for ln in self.notes.splitlines()]
            return [f"{ind}notes: {body[0]}"] + [NOTES_CONTINUATION_INDENT + ln for ln in body[1:]]
        if key in ("depends", "supersedes", "duplicates", "refs"):
            vals = getattr(self, key)
            return [f"{ind}{key}: {', '.join(vals)}"] if vals else []
        val = getattr(self, key)
        return [f"{ind}{key}: {val}"] if val else []

    def _patched(self) -> str:
        """Rewrite only the parts of the source that changed since the parse."""
        status0, description0, fields0 = self._snapshot
        lines = self.raw.split("\n")
        now = self._field_values()
        edits: list[tuple[int, int, list[str]]] = []
        inserts: list[str] = []
        for key, value in now.items():
            if value == fields0[key]:
                continue
            keys = [key]
            if key == "priority" and "project" in self._spans:
                keys = ["priority", "project"]
            for k in keys:
                new = self._render_field(k)
                if k in self._spans:
                    start, end = self._spans[k]
                    edits.append((start, end, new))
                else:
                    inserts.extend(new)
        if inserts:
            at = max([end for _, end in self._spans.values()] + [1])
            edits.append((at, at, inserts))
        for start, end, new in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
            lines[start:end] = new
        if self._status_key() != status0 or self.description != description0:
            lines[0] = self._header()
        return "\n".join(lines)

    def _header(self) -> str:
        checkbox = {"OPEN": " ", "CLAIMED": ">", "PARTIAL": ">",
                    "COMPETING": "?", "REVIEW": "?", "HELD": " ",
                    "BLOCKED": " ", "DONE": "x", "CANCELLED": "x"}[self.state.value]
        return f"- [{checkbox}] [{self.id}] [{self._render_stamp()}] {self.description}"

    def to_line(self) -> str:
        """Render item back to queue.md line format.

        An item that was read from queue.md keeps its source text: an
        unchanged item is returned verbatim, and a changed item has only the
        changed header or field lines replaced.
        """
        if self.raw and self._snapshot is not None:
            return self._patched()
        line = self._header()
        fields = []
        fields.append(f"priority: {self.priority.value} | project: {self.project}")
        if self.notes:
            fields.append("notes: " + ("\n" + NOTES_CONTINUATION_INDENT).join(
                ln.strip() for ln in self.notes.splitlines()))
        if self.depends:
            fields.append(f"depends: {', '.join(self.depends)}")
        if self.supersedes:
            fields.append(f"supersedes: {', '.join(self.supersedes)}")
        if self.duplicates:
            fields.append(f"duplicates: {', '.join(self.duplicates)}")
        if self.refs:
            fields.append(f"refs: {', '.join(self.refs)}")
        if self.proof:
            fields.append(f"proof: {self.proof}")
        if self.inspect_fails:
            fields.append(f"inspect_fails: {self.inspect_fails}")
        if self.max_retries:
            fields.append(f"max_retries: {self.max_retries}")
        if fields:
            line += "\n      " + "\n      ".join(fields)
        return line

    def _render_stamp(self) -> str:
        # A status the tool did not change keeps the text it was written with.
        if (self.stamp_raw and self._snapshot is not None
                and self._status_key() == self._snapshot[0]):
            return self.stamp_raw
        now = _now_ts()
        if self.state == ItemState.OPEN:
            return "OPEN"
        elif self.state == ItemState.CLAIMED:
            return f"CLAIMED · {self.claimed_by} · {_fmt_ts(self.claimed_at)}"
        elif self.state == ItemState.PARTIAL:
            return f"CLAIMED · {self.claimed_by} · {_fmt_ts(self.claimed_at)} · PARTIAL"
        elif self.state == ItemState.COMPETING:
            return f"COMPETING · {self.claimed_by} · {_fmt_ts(self.claimed_at)}"
        elif self.state == ItemState.REVIEW:
            return f"REVIEW · {self.claimed_by} · {_fmt_ts(self.claimed_at)}"
        elif self.state == ItemState.BLOCKED:
            reason = self.notes.removeprefix("BLOCKED: ") if self.notes else "unknown"
            # The stamp sits inside [...] on one line: a newline or a bracket
            # in the reason makes the whole item line unparseable.
            reason = (reason.splitlines() or ["unknown"])[0]
            reason = reason.replace("[", "(").replace("]", ")").strip() or "unknown"
            return f"BLOCKED · {reason}"
        elif self.state == ItemState.DONE:
            return f"DONE · {_fmt_ts(self.done_at or utcnow())}"
        elif self.state == ItemState.CANCELLED:
            return "CANCELLED"
        elif self.state == ItemState.HELD:
            return "HELD"
        return "OPEN"


@dataclass
class SwarmState:
    """Parsed representation of state.md."""

    last_touched: datetime | None = None
    last_agent: str = "unknown"
    current_focus: str = ""
    active_items: list[str] = field(default_factory=list)
    blockers: str = "None"
    ready_for_pickup: list[str] = field(default_factory=list)
    handoff_note: str = ""

    STATE_FIELDS = {
        "Last touched": "last_touched_raw",
        "Current focus": "current_focus",
        "Active items": "active_items_raw",
        "Blockers": "blockers",
        "Ready for pickup": "ready_for_pickup_raw",
    }


@dataclass
class Claim:
    """A claim file in .swarm/claims/."""
    item_id: str
    agent_id: str
    state: ItemState
    timestamp: datetime
    proof: str = ""
    note: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Claim":
        return cls(
            item_id=d["item_id"],
            agent_id=d["agent_id"],
            state=ItemState(d["state"]),
            timestamp=datetime.fromisoformat(d["timestamp"].rstrip("Z")),
            proof=d.get("proof", ""),
            note=d.get("note", ""),
        )

    def to_dict(self) -> dict:
        return {
            "item_id": self.item_id,
            "agent_id": self.agent_id,
            "state": self.state.value,
            "timestamp": self.timestamp.isoformat() + "Z",
            "proof": self.proof,
            "note": self.note,
        }


@dataclass
class SwarmPaths:
    """Resolved paths for a .swarm/ directory."""

    root: Path           # the .swarm/ directory
    bootstrap: Path
    context: Path
    state: Path
    queue: Path
    memory: Path
    workflows: Path
    claims: Path

    @classmethod
    def from_swarm_dir(cls, swarm: Path) -> "SwarmPaths":
        """Construct SwarmPaths directly from a .swarm/ directory path."""
        return cls(
            root=swarm,
            bootstrap=swarm / "BOOTSTRAP.md",
            context=swarm / "context.md",
            state=swarm / "state.md",
            queue=swarm / "queue.md",
            memory=swarm / "memory.md",
            workflows=swarm / "workflows",
            claims=swarm / "claims",
        )

    @classmethod
    def find(cls, start: Path | str = ".") -> "SwarmPaths | None":
        """Walk up from start until .swarm/ is found (max 5 levels)."""
        p = Path(start).resolve()
        for _ in range(5):
            swarm = p / ".swarm"
            if swarm.is_dir():
                return cls(
                    root=swarm,
                    bootstrap=swarm / "BOOTSTRAP.md",
                    context=swarm / "context.md",
                    state=swarm / "state.md",
                    queue=swarm / "queue.md",
                    memory=swarm / "memory.md",
                    workflows=swarm / "workflows",
                    claims=swarm / "claims",
                )
            parent = p.parent
            if parent == p:
                break
            p = parent
        return None

    def is_org_level(self) -> bool:
        """True if this .swarm/ is at org level (no .git/ in parent)."""
        return not (self.root.parent / ".git").exists()


# --- Helpers ---

def _parse_ts(s: str) -> datetime | None:
    try:
        return datetime.strptime(s.rstrip("Z"), "%Y-%m-%dT%H:%M")
    except ValueError:
        return None


def _fmt_ts(dt: datetime | None) -> str:
    if dt is None:
        return _now_ts()
    return dt.strftime("%Y-%m-%dT%H:%MZ")


def _now_ts() -> str:
    return utcnow().strftime("%Y-%m-%dT%H:%MZ")

"""Tests for dot_swarm.prune (swarm prune / swarm detail).

Each test builds a throwaway git repository in a temporary folder.
"""
import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from dot_swarm import prune as prune_mod

QUEUE = """# Queue — test

Item IDs are never reused.

---

## Active

- [ ] [API-010] [OPEN · 2026-12-01] Open item that stays
      next: claude-code writes the plan
      chain: PR #1

- [x] [API-009] [DONE · claude-code 2026-11-01 · abc1234] Closed item with a code block
      notes: the block below has lines at column 0
```
## not a heading
- [ ] [API-999] [OPEN] not an item
```
      chain: PR #9; log 2026-11-01T00:00:00Z

- [x] [API-052/053] [DONE · 2026-08-28 claude-code] Two ids in one item
      notes: no chain line here
- [~] [API-007] [SUPERSEDED by API-010 · 2025-12-30] Closed by the status word
- [x] [API-011] [DONE · 2026-12-18] Closed two days ago

<!-- banner -->

## Done

- [x] [API-001] Old item with no date
"""

STATE = """# State — test

**Last touched**: 2026-12-15 by claude-code — newest entry.
second line of the newest entry
**Last touched**: 2026-08-25 by claude-code — older entry.
**Open**: belongs to the older entry
**Previously touched**: 2026-08-12 — old.
**Current focus**: the focus
**Active items**: none
**Blockers**: none

## Handoff Note

Newest handoff, 2026-12-15.

### Detail

text

## Previous Handoff

Old handoff 2026-06-09.

```
## in a fence
```

## Division Snapshot

stays

## Handoff Note

An older handoff note from 2025-11-02.
"""


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout


def run(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = prune_mod.main([str(a) for a in args])
    return SimpleNamespace(returncode=code or 0, stdout=out.getvalue(), stderr=err.getvalue())


class PruneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        self.swarm = self.repo / ".swarm"
        self.swarm.mkdir()
        (self.swarm / "queue.md").write_text(QUEUE, encoding="utf-8", newline="\n")
        (self.swarm / "state.md").write_text(STATE, encoding="utf-8", newline="\n")
        git(self.repo, "init", "-q")
        git(self.repo, "config", "core.autocrlf", "false")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "user.name", "test")
        self.commit("start")

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, msg):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", msg)

    def prune(self, *extra):
        return run("prune", "--swarm", self.swarm, "--today", "2026-12-20", *extra)

    def read(self, rel):
        return (self.swarm / rel).read_text(encoding="utf-8")

    def test_moves_closed_items_verbatim_and_keeps_open(self):
        r = self.prune()
        self.assertEqual(r.returncode, 0, r.stderr)
        live = self.read("queue.md")
        self.assertIn("[API-010]", live)
        self.assertIn("[API-011]", live)          # closed 2 days ago: inside the 7 days
        self.assertIn("<!-- banner -->", live)
        self.assertIn("## Done", live)
        for gone in ("[API-009]", "[API-052/053]", "[API-007]", "[API-001]", "API-999"):
            self.assertNotIn(gone, live)
        a26 = self.read("archive/queue-2026.md")
        block = QUEUE[QUEUE.index("- [x] [API-009]"):QUEUE.index("- [x] [API-052/053]")]
        self.assertIn(block, a26)                 # code block moved with its item, byte for byte
        self.assertIn("[API-052/053]", a26)
        self.assertIn("[API-007]", self.read("archive/queue-2025.md"))
        self.assertIn("[API-001]", self.read("archive/queue-undated.md"))
        self.assertIn("API-009 API-052/053 API-007 API-001", r.stdout)
        self.assertIn("closed items kept", r.stdout)
        self.assertIn("no `chain:` line: 3", r.stdout)

    def test_min_age_zero_moves_recent_closed_item(self):
        self.prune("--min-age-days", "0")
        self.assertNotIn("[API-011]", self.read("queue.md"))
        self.assertIn("[API-011]", self.read("archive/queue-2026.md"))

    def test_index_lists_each_id_and_next_id_counts_the_archive(self):
        self.prune("--min-age-days", "0")
        index = self.read("archive/INDEX.md")
        for i in ("API-001", "API-007", "API-009", "API-011", "API-052", "API-053"):
            self.assertEqual(index.count(f"| {i} |"), 1, i)
        self.assertIn("API-053", index.split("| id |")[0])   # newest-number line
        self.assertEqual(run("next-id", "--swarm", self.swarm, "API").stdout.strip(), "API-054")

    def test_list_prints_one_line_for_each_live_item(self):
        self.prune()
        out = run("list", "--swarm", self.swarm).stdout.splitlines()
        self.assertEqual(len(out), 2)
        self.assertTrue(out[0].startswith("[ ] API-010 [OPEN · 2026-12-01] Open item"))

    def detail(self, *extra):
        return run("detail", "--swarm", self.swarm, *extra)

    def test_detail_moves_narrative_and_keeps_the_field_lines(self):
        r = self.detail()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("items with text moved to .swarm/items/: 2", r.stdout)
        live = self.read("queue.md")
        self.assertIn(
            "- [x] [API-009] [DONE · claude-code 2026-11-01 · abc1234] Closed item with a code block\n"
            "      chain: PR #9; log 2026-11-01T00:00:00Z\n"
            "      detail: .swarm/items/API-009.md\n\n", live)
        self.assertNotIn("## not a heading", live)
        item = self.read("items/API-009.md")
        self.assertTrue(item.startswith("# API-009: Closed item with a code block\n"))
        self.assertIn("      notes: the block below has lines at column 0\n```\n## not a heading\n"
                      "- [ ] [API-999] [OPEN] not an item\n```\n", item)
        self.assertNotIn("DONE", item)                       # no status in the item file
        self.assertIn("no chain line here", self.read("items/API-052_053.md"))
        # an item that has only field lines does not change
        self.assertIn("      next: claude-code writes the plan\n      chain: PR #1\n\n", live)
        self.assertFalse((self.swarm / "items" / "API-010.md").exists())

    def test_detail_second_run_changes_nothing_and_verify_passes(self):
        self.detail()
        r = run("verify", "--swarm", self.swarm, "--base", "HEAD")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.commit("detail")
        snapshot = {p: p.read_bytes() for p in self.swarm.rglob("*") if p.is_file()}
        r = self.detail()
        self.assertIn("items with text moved to .swarm/items/: 0", r.stdout)
        self.assertEqual(snapshot, {p: p.read_bytes() for p in self.swarm.rglob("*") if p.is_file()})

    def test_detail_moves_a_field_that_is_longer_than_four_lines(self):
        long_next = "      next: step 1\n" + "".join(f"            line {n}\n" for n in range(2, 7))
        q = self.swarm / "queue.md"
        q.write_text(QUEUE.replace("      next: claude-code writes the plan\n", long_next), encoding="utf-8", newline="\n")
        self.commit("long next")
        self.detail()
        live = self.read("queue.md")
        self.assertIn("] Open item that stays\n      chain: PR #1\n      detail: .swarm/items/API-010.md\n", live)
        self.assertIn(long_next, self.read("items/API-010.md"))
        self.assertEqual(run("verify", "--swarm", self.swarm, "--base", "HEAD").returncode, 0)

    def test_detail_skip_ids_and_dirty_refusal(self):
        r = self.detail("--skip-ids", "API-009")
        self.assertIn("moved to .swarm/items/: 1", r.stdout)
        self.assertIn("## not a heading", self.read("queue.md"))
        r = self.detail()                                   # queue.md now has uncommitted changes
        self.assertEqual(r.returncode, 2)
        self.assertIn("REFUSED", r.stderr)

    def test_index_has_the_chain_and_the_detail_file(self):
        self.detail()
        self.commit("detail")
        self.prune("--min-age-days", "0")
        index = self.read("archive/INDEX.md")
        row9 = next(l for l in index.splitlines() if l.startswith("| API-009 |"))
        self.assertIn("| PR #9; log 2026-11-01T00:00:00Z; detail .swarm/items/API-009.md |", row9)
        row52 = next(l for l in index.splitlines() if l.startswith("| API-052 |"))
        self.assertIn("none recorded; detail .swarm/items/API-052_053.md", row52)
        r = run("verify", "--swarm", self.swarm, "--base", "HEAD~1")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_second_run_changes_nothing(self):
        self.prune()
        self.commit("prune")
        snapshot = {p: p.read_bytes() for p in self.swarm.rglob("*") if p.is_file()}
        r = self.prune()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("queue items moved: 0", r.stdout)
        self.assertIn("state blocks moved: 0", r.stdout)
        self.assertEqual(snapshot, {p: p.read_bytes() for p in self.swarm.rglob("*") if p.is_file()})
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_refuses_when_a_target_file_has_uncommitted_changes(self):
        q = self.swarm / "queue.md"
        q.write_text(QUEUE + "\n- [ ] [API-012] [OPEN] not committed\n", encoding="utf-8", newline="\n")
        before = q.read_bytes()
        r = self.prune()
        self.assertEqual(r.returncode, 2)
        self.assertIn("REFUSED", r.stderr)
        self.assertEqual(q.read_bytes(), before)
        self.assertFalse((self.swarm / "archive").exists())

    def test_dry_run_writes_nothing(self):
        r = self.prune("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("DRY RUN", r.stdout)
        self.assertEqual(self.read("queue.md"), QUEUE)
        self.assertFalse((self.swarm / "archive").exists())

    def test_refuses_when_a_closed_id_is_already_in_the_archive(self):
        self.prune()
        self.commit("prune")
        q = self.swarm / "queue.md"
        q.write_text(self.read("queue.md") + "- [x] [API-009] [DONE · 2026-11-02] same id again\n", encoding="utf-8", newline="\n")
        self.commit("duplicate")
        r = self.prune()
        self.assertEqual(r.returncode, 2)
        self.assertIn("API-009", r.stderr)

    def test_state_keeps_newest_entry_fields_and_newest_handoff(self):
        self.prune()
        live = self.read("state.md")
        self.assertIn("newest entry.\nsecond line of the newest entry\n", live)
        for keep in ("**Current focus**: the focus", "**Active items**", "**Blockers**",
                     "Newest handoff", "### Detail", "## Division Snapshot"):
            self.assertIn(keep, live)
        for gone in ("older entry", "belongs to the older entry", "Previously touched",
                     "Old handoff", "## in a fence", "An older handoff note"):
            self.assertNotIn(gone, live)
        a26 = self.read("archive/state-2026.md")
        self.assertIn("older entry.\n**Open**: belongs to the older entry\n", a26)
        self.assertIn("## Previous Handoff\n\nOld handoff 2026-06-09.\n\n```\n## in a fence\n```\n", a26)
        self.assertIn("An older handoff note", self.read("archive/state-2025.md"))

    def test_verify_passes_after_prune_and_fails_after_a_loss(self):
        self.prune()
        r = run("verify", "--swarm", self.swarm, "--base", "HEAD")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("VERIFY PASS", r.stdout)
        a = self.swarm / "archive" / "queue-2026.md"
        a.write_text(a.read_text(encoding="utf-8").replace("      notes: no chain line here\n", ""), encoding="utf-8", newline="\n")
        r = run("verify", "--swarm", self.swarm, "--base", "HEAD")
        self.assertEqual(r.returncode, 1)
        self.assertIn("VERIFY FAIL", r.stdout)

    def test_verify_fails_when_an_id_is_present_twice(self):
        self.prune()
        q = self.swarm / "queue.md"
        q.write_text(self.read("queue.md") + "- [x] [API-009] [DONE] copy\n", encoding="utf-8", newline="\n")
        r = run("verify", "--swarm", self.swarm, "--base", "HEAD")
        self.assertEqual(r.returncode, 1)
        self.assertIn("API-009(x2)", r.stdout)


if __name__ == "__main__":
    unittest.main()

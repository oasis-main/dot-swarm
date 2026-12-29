"""Lossless queue rewrite, held items, archive-aware numbering (SWC-054).

queue.md is edited by hand as well as by the CLI. These tests pin the rule
that a CLI write changes only what the command is about: a field, a status
text or a section the parser does not know comes back unchanged.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from dot_swarm import comments as comments_mod
from dot_swarm.cli import cli
from dot_swarm.models import ItemState, SwarmPaths
from dot_swarm.operations import (
    add_item, block_item, claim_item, done_item, next_item_id, read_queue,
    ready_items, write_queue,
)

QUEUE = """# Queue — demo (hand-written title)

A paragraph that a person wrote above the sections.

---

## Active

Text between the heading and the first item.

- [ ] [API-042] [MERGED PR #118 2026-03-01 · not deployed] Rate limit on the export endpoint
      chain: PR #118
      priority: high | project: api-hardening | team: platform
      next: load test at 200 requests a second,
        then set the limit
      detail: .swarm/items/API-042.md

## Pending

- [ ] [API-044] [OPEN · 2026-03-02 · design written] Pagination for the audit log
      priority: low | project: api-hardening
      refs: docs/AUDIT.md,
            docs/PAGING.md
- [ ] [API-043] [OPEN] Token rotation
      priority: high | project: security
      notes: first line
             second line
      blocked: waits for the key service
- [ ] [API-045] [HELD · frozen until Q3] Export to parquet
      priority: high | project: export

## Held (project freeze)

- [ ] [API-030] [HELD · 2026-01-10] Old idea that waits
      priority: low | project: misc
      next: nothing

## Done

- [x] [API-041] [DONE · alice 2026-02-20 · PR #110] Health endpoint
      chain: PR #110
"""


@pytest.fixture
def paths(tmp_path: Path) -> SwarmPaths:
    swarm = tmp_path / ".swarm"
    swarm.mkdir()
    (swarm / "queue.md").write_text(QUEUE, encoding="utf-8", newline="\n")
    return SwarmPaths.from_swarm_dir(swarm)


def _nonblank(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.strip()]


def _text(paths: SwarmPaths) -> str:
    return paths.queue.read_text(encoding="utf-8")


def test_rewrite_without_a_change_keeps_every_line(paths):
    active, pending, done = read_queue(paths)
    write_queue(paths, active, pending, done)
    # Pending is sorted by priority on a write, so compare as sets of lines.
    assert sorted(_nonblank(_text(paths))) == sorted(_nonblank(QUEUE))
    # A second rewrite is byte-stable.
    once = _text(paths)
    write_queue(paths, *read_queue(paths))
    assert _text(paths) == once


def test_preamble_lead_text_and_unknown_section_survive(paths):
    write_queue(paths, *read_queue(paths))
    text = _text(paths)
    assert text.startswith("# Queue — demo (hand-written title)\n\nA paragraph that a person wrote")
    assert "## Active\n\nText between the heading and the first item.\n\n- [ ] [API-042]" in text
    held = QUEUE[QUEUE.index("## Held"):QUEUE.index("## Done")]
    assert held in text
    assert text.index("## Pending") < text.index("## Held (project freeze)") < text.index("## Done")


def test_free_form_status_text_is_kept_and_read(paths):
    active, pending, done = read_queue(paths)
    by_id = {i.id: i for i in active + pending + done}
    assert by_id["API-042"].state == ItemState.OPEN
    assert by_id["API-042"].chain == "PR #118"
    assert by_id["API-042"].detail == ".swarm/items/API-042.md"
    assert by_id["API-041"].state == ItemState.DONE
    assert by_id["API-045"].state == ItemState.HELD
    write_queue(paths, active, pending, done)
    assert "[MERGED PR #118 2026-03-01 · not deployed]" in _text(paths)
    assert "[DONE · alice 2026-02-20 · PR #110]" in _text(paths)


def test_claim_changes_the_header_only(paths):
    claim_item(paths, "API-043", "bob")
    text = _text(paths)
    block = text[text.index("[API-043]"):]
    assert "CLAIMED · bob" in block.splitlines()[0]
    assert ("      priority: high | project: security\n"
            "      notes: first line\n"
            "             second line\n"
            "      blocked: waits for the key service\n") in text
    # The other items did not change.
    for line in _nonblank(QUEUE):
        if "[API-043]" not in line:
            assert line in text


def test_done_with_chain_writes_one_chain_line(paths):
    claim_item(paths, "API-043", "bob")
    done_item(paths, "API-043", "bob", chain="PR #120")
    _, _, done = read_queue(paths)
    item = next(i for i in done if i.id == "API-043")
    assert item.chain == "PR #120"
    assert _text(paths).count("chain: PR #120") == 1
    assert "blocked: waits for the key service" in _text(paths)
    # A second value replaces the line.
    item.set_extra_field("chain", "PR #120; commit 3fa9c21")
    assert item.to_line().count("chain:") == 1
    assert "chain: PR #120; commit 3fa9c21" in item.to_line()


def test_a_changed_field_is_replaced_in_place(paths):
    block_item(paths, "API-042", "waits for load test hardware")
    text = _text(paths)
    block = text[text.index("- [ ] [API-042]"):text.index("## Pending")]
    assert "[BLOCKED · waits for load test hardware]" in block
    assert "priority: high | project: api-hardening | team: platform" in block
    assert "      next: load test at 200 requests a second,\n        then set the limit\n" in block
    assert "detail: .swarm/items/API-042.md" in block
    assert block.count("notes:") == 1


def test_held_items_are_not_ready_and_cannot_be_claimed(paths):
    ready = {i.id for i in ready_items(paths)}
    assert "API-045" not in ready and "API-030" not in ready
    assert {"API-043", "API-044"} <= ready
    with pytest.raises(ValueError, match="HELD"):
        claim_item(paths, "API-045", "bob")
    with pytest.raises(ValueError, match="not found"):
        claim_item(paths, "API-030", "bob")


def test_next_number_counts_other_sections_archive_and_item_files(paths):
    assert next_item_id(paths, "API") == "API-046"
    archive = paths.root / "archive"
    archive.mkdir()
    (archive / "INDEX.md").write_text(
        "| id | closed | file | status | title | chain |\n|---|---|---|---|---|---|\n"
        "| API-060 | 2026-01-01 | queue-2026.md | DONE | old | PR #1 |\n",
        encoding="utf-8", newline="\n")
    assert next_item_id(paths, "API") == "API-061"
    (archive / "queue-2026.md").write_text(
        "- [x] [API-071/072] [DONE · 2026-01-02] two ids\n", encoding="utf-8", newline="\n")
    assert next_item_id(paths, "API") == "API-073"
    items = paths.root / "items"
    items.mkdir()
    (items / "API-080.md").write_text("# API-080\n", encoding="utf-8", newline="\n")
    assert next_item_id(paths, "API") == "API-081"
    new = add_item(paths, "A new item", division_code="API")
    assert new.id == "API-081"
    assert "## Held (project freeze)" in _text(paths)


def test_canonical_queue_is_written_as_before(tmp_path):
    swarm = tmp_path / ".swarm"
    swarm.mkdir()
    paths = SwarmPaths.from_swarm_dir(swarm)
    add_item(paths, "First", division_code="API")
    first = _text(paths)
    assert first.splitlines()[0].startswith("# Queue — ")
    assert "## Active\n\n## Pending\n\n- [ ] [API-001] [OPEN] First\n" in first
    assert first.rstrip().endswith("## Done")


def test_comments_command_shows_item_file_sections(paths):
    items = paths.root / "items"
    items.mkdir()
    (items / "API-042.md").write_text(
        "# API-042: Rate limit\n\nWhy: the export endpoint has no limit.\n\n"
        "## Feedback\n\n- 2026-03-03 · dana · PR #118\n  Use a token bucket.\n\n"
        "```\n## Discussion\nnot a heading\n```\n\n"
        "## Other\n\nnot shown\n",
        encoding="utf-8", newline="\n")
    sections = comments_mod.read_item_sections(paths, "API-042")
    assert list(sections) == ["Feedback"]
    assert "not a heading" in sections["Feedback"]
    comments_mod.add_comment(paths, "API-042", "erin", "Agreed.")
    result = CliRunner().invoke(cli, ["--path", str(paths.root.parent), "comments", "API-042"])
    assert result.exit_code == 0, result.output
    assert "## Feedback  (.swarm/items/API-042.md)" in result.output
    assert "Use a token bucket." in result.output
    assert "Agreed." in result.output
    assert "not shown" not in result.output


def _git(repo: Path, *args: str) -> None:
    import subprocess
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_detail_and_prune_commands(paths):
    repo = paths.root.parent
    _git(repo, "init", "-q")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "start")
    runner = CliRunner()
    base = ["--path", str(repo)]

    result = runner.invoke(cli, base + ["detail"])
    assert result.exit_code == 0, result.output
    assert (paths.root / "items" / "API-043.md").is_file()
    assert "second line" in (paths.root / "items" / "API-043.md").read_text(encoding="utf-8")
    assert "detail: .swarm/items/API-043.md" in _text(paths)

    # Uncommitted changes in a file the command would write: refuse.
    result = runner.invoke(cli, base + ["prune", "--min-age-days", "0"])
    assert result.exit_code == 2
    assert "[API-041]" in _text(paths)

    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "detail")
    result = runner.invoke(cli, base + ["prune", "--min-age-days", "0", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "[API-041]" in _text(paths)
    result = runner.invoke(cli, base + ["prune", "--min-age-days", "0"])
    assert result.exit_code == 0, result.output
    assert "[API-041]" not in _text(paths)
    index = (paths.root / "archive" / "INDEX.md").read_text(encoding="utf-8")
    assert "| API-041 | 2026-02-20 | queue-2026.md | DONE | Health endpoint | PR #110" in index
    # The held section and the live items are still there, and the tool reads the result.
    assert "## Held (project freeze)" in _text(paths)
    active, pending, _ = read_queue(paths)
    assert {i.id for i in active + pending} == {"API-042", "API-043", "API-044", "API-045"}
    assert next_item_id(paths, "API") == "API-046"

    result = runner.invoke(cli, base + ["prune", "--verify", "HEAD~1"])
    assert result.exit_code == 0, result.output
    assert "VERIFY PASS" in result.output


# --- regressions from the review of the lossless rewrite -------------------

def _fresh(tmp_path: Path, queue: str) -> SwarmPaths:
    swarm = tmp_path / ".swarm"
    swarm.mkdir()
    (swarm / "queue.md").write_text(queue, encoding="utf-8", newline="\n")
    return SwarmPaths.from_swarm_dir(swarm)


def test_claim_trail_does_not_overwrite_a_hand_written_held_or_closed_status(tmp_path):
    paths = _fresh(tmp_path, "## Active\n\n## Pending\n\n"
                   "- [ ] [API-001] [OPEN] one\n      priority: medium | project: misc\n\n"
                   "- [ ] [API-002] [OPEN] two\n      priority: medium | project: misc\n\n## Done\n")
    claim_item(paths, "API-001", "bob")
    claim_item(paths, "API-002", "bob")
    text = _text(paths)
    lines = text.splitlines()
    for n, ln in enumerate(lines):
        if "[API-001]" in ln:
            lines[n] = "- [ ] [API-001] [HELD · frozen project until Q2] one"
        if "[API-002]" in ln:
            lines[n] = "- [x] [API-002] [SUPERSEDED · by API-050] two"
    paths.queue.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    add_item(paths, "three", division_code="API")
    text = _text(paths)
    assert "- [ ] [API-001] [HELD · frozen project until Q2] one" in text
    assert "- [x] [API-002] [SUPERSEDED · by API-050] two" in text


def test_code_fence_inside_an_item_stays_with_the_item(tmp_path):
    paths = _fresh(tmp_path, "## Active\n\n"
                   "- [ ] [API-009] [OPEN] item with a block\n"
                   "      priority: medium | project: misc\n"
                   "```\n## Pending\n- [ ] [API-999] [OPEN] not an item\n```\n"
                   "      chain: PR #9\n\n"
                   "## Pending\n\n- [ ] [API-010] [OPEN] other\n      priority: low | project: misc\n\n## Done\n")
    active, pending, done = read_queue(paths)
    assert [i.id for i in active] == ["API-009"] and [i.id for i in pending] == ["API-010"]
    done_item(paths, "API-009", "bob")
    active, pending, done = read_queue(paths)
    assert active == [] and [i.id for i in pending] == ["API-010"] and [i.id for i in done] == ["API-009"]
    text = _text(paths)
    block = text[text.index("## Done"):]
    assert "```\n## Pending\n- [ ] [API-999] [OPEN] not an item\n```\n      chain: PR #9" in block


def test_text_after_an_item_does_not_move_with_the_item(tmp_path):
    paths = _fresh(tmp_path, "## Active\n\n"
                   "- [ ] [API-001] [OPEN] first\n      priority: medium | project: misc\n\n"
                   "- [ ] [API-052/053] [OPEN] hand-written item with two ids\n      next: stays here\n\n"
                   "### Next sprint\n\n<!-- add active items above -->\n\n"
                   "- [ ] [API-002] [OPEN] second\n      priority: medium | project: misc\n\n"
                   "---\n\n## Pending\n\n## Done\n")
    claim_item(paths, "API-001", "bob")
    done_item(paths, "API-001", "bob", chain="PR #1")
    text = _text(paths)
    active_part = text[text.index("## Active"):text.index("## Pending")]
    done_part = text[text.index("## Done"):]
    for kept in ("[API-052/053]", "      next: stays here", "### Next sprint",
                 "<!-- add active items above -->", "[API-002]", "---"):
        assert kept in active_part and kept not in done_part
    assert active_part.index("[API-052/053]") < active_part.index("### Next sprint") < active_part.index("[API-002]")
    assert "[API-001]" in done_part and "chain: PR #1" in done_part
    assert next_item_id(paths, "API") == "API-054"


def test_chain_is_not_confused_with_a_notes_line_and_replaces_a_wrapped_value(tmp_path):
    paths = _fresh(tmp_path, "## Active\n\n## Pending\n\n"
                   "- [ ] [API-001] [OPEN] one\n"
                   "      priority: medium | project: misc\n"
                   "      notes: see the\n"
                   "             chain: of events in the log\n\n"
                   "- [ ] [API-002] [OPEN] two\n"
                   "      priority: medium | project: misc\n"
                   "      chain: PR #1;\n"
                   "        log 2026-11-01\n"
                   "      detail: .swarm/items/API-002.md\n\n## Done\n")
    _, pending, _ = read_queue(paths)
    assert pending[0].chain == ""
    assert pending[1].chain == "PR #1; log 2026-11-01"
    done_item(paths, "API-001", "bob", note="n1", chain="PR #2")
    done_item(paths, "API-002", "bob", chain="PR #3")
    text = _text(paths)
    assert "chain: of events in the log" in text
    assert text.count("      chain: PR #2\n") == 1
    assert text.count("      chain: PR #3\n") == 1
    assert "log 2026-11-01" not in text
    assert "      detail: .swarm/items/API-002.md" in text


def test_prune_verify_fails_on_a_ref_that_does_not_exist(paths):
    repo = paths.root.parent
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "start")
    result = CliRunner().invoke(cli, ["--path", str(repo), "prune", "--verify", "no-such-ref"])
    assert result.exit_code == 2
    assert "VERIFY PASS" not in result.output

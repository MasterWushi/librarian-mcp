"""Tests for read_concept + enrich_concept — slice 3.

Covers:
  - read_concept: full note retrieval, slug normalization, missing note
  - enrich_concept: section append, section creation, source immutability,
    timestamp update, missing note, empty section/content, git commit
  - append_under_section: unit tests for the section helper
  - Slice-2 repairs: force+exists guard, MOC normalization

Each test uses a fresh tmp vault to avoid cross-test leakage.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from librarian.linkgraph import append_under_section
from librarian.vault import (
    create_concept,
    enrich_concept,
    init_vault,
    list_notes,
    parse_frontmatter,
    read_concept,
    serialize_frontmatter,
    utc_now_iso,
)


def _read_parsed(vault: Path, slug: str) -> tuple[dict, str]:
    """Helper: read_concept now returns raw string; parse for tests."""
    raw = read_concept(vault, slug)
    return parse_frontmatter(raw)


# ─── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture()
def vault(tmp_path: Path) -> Path:
    """An initialized vault with root MOC."""
    v = tmp_path / "vault"
    init_vault(v)
    return v


@pytest.fixture()
def ai_moc(vault: Path) -> str:
    """Create an 'ai' MOC under root. Returns its slug."""
    create_concept(
        vault=vault,
        slug="ai",
        type="moc",
        title="Artificial Intelligence",
        description="MOC for AI concepts.",
        tags=["ai", "moc"],
        moc="root",
    )
    return "ai"


@pytest.fixture()
def concept_note(vault: Path, ai_moc: str) -> str:
    """Create a concept note with a body section. Returns its slug."""
    create_concept(
        vault=vault,
        slug="machine-learning",
        type="concept",
        title="Machine Learning",
        description="A field of AI.",
        tags=["ai", "ml"],
        moc="ai",
        body="## Summary\n\nML is a subset of AI.\n\n## Details\n\nSupervised, unsupervised, RL.\n",
    )
    return "machine-learning"


@pytest.fixture()
def source_note(vault: Path, ai_moc: str) -> str:
    """Create a source note. Returns its slug."""
    create_concept(
        vault=vault,
        slug="expert-article",
        type="source",
        title="Expert Article",
        description="Raw source material.",
        tags=["ai"],
        moc="ai",
        body="Original expert content here.\n",
    )
    return "expert-article"


# ─── append_under_section (unit tests) ───────────────────────────────────────

class TestAppendUnderSection:
    def test_creates_heading_when_absent(self) -> None:
        body = "## Summary\n\nExisting content.\n"
        result = append_under_section(body, "Details", "New details here.")
        assert "## Details" in result
        assert "New details here." in result
        assert "## Summary" in result  # existing content preserved

    def test_appends_to_existing_section(self) -> None:
        body = "## Summary\n\nExisting.\n\n## Details\n\nOld details.\n"
        result = append_under_section(body, "Details", "New details.")
        assert "Old details." in result
        assert "New details." in result
        # New content comes after old content
        assert result.index("Old details.") < result.index("New details.")

    def test_inserts_before_next_heading(self) -> None:
        body = "## Summary\n\nText.\n\n## Details\n\nDetail text.\n\n## Sources\n\nSource link.\n"
        result = append_under_section(body, "Details", "More details.")
        assert "More details." in result
        assert "## Sources" in result
        # "More details." appears before "## Sources"
        assert result.index("More details.") < result.index("## Sources")

    def test_preserves_content_before_section(self) -> None:
        body = "## Summary\n\nImportant text.\n\n## Details\n\nDetail.\n"
        result = append_under_section(body, "Details", "Extra.")
        assert "Important text." in result
        assert result.index("Important text.") < result.index("Extra.")

    def test_preserves_content_after_section(self) -> None:
        body = "## Details\n\nDetail.\n\n## Sources\n\nSource.\n"
        result = append_under_section(body, "Details", "More.")
        assert "Source." in result
        assert "## Sources" in result

    def test_empty_body_creates_section(self) -> None:
        result = append_under_section("", "Summary", "Content here.")
        assert "## Summary" in result
        assert "Content here." in result

    def test_section_at_end_of_body(self) -> None:
        body = "## Summary\n\nText.\n\n## Details\n\nExisting.\n"
        result = append_under_section(body, "Details", "Appended.")
        # "Appended." should be after "Existing."
        assert result.index("Existing.") < result.index("Appended.")

    def test_section_heading_with_exact_match(self) -> None:
        """Should not match '## Details Extra' when looking for '## Details'."""
        body = "## Details Extra\n\nNot the right section.\n"
        result = append_under_section(body, "Details", "Content.")
        # Should create a new ## Details section since "## Details Extra" didn't match
        assert "## Details" in result
        assert "Content." in result
        assert "## Details Extra" in result  # original preserved

    def test_content_not_duplicated(self) -> None:
        body = "## Summary\n\nExisting.\n"
        result = append_under_section(body, "Summary", "New.")
        assert result.count("New.") == 1

    def test_existing_content_preserved_exactly(self) -> None:
        body = "## Summary\n\nLine one.\n\nLine two.\n"
        result = append_under_section(body, "Summary", "Line three.")
        assert "Line one." in result
        assert "Line two." in result
        assert "Line three." in result


# ─── read_concept ─────────────────────────────────────────────────────────────

class TestReadConcept:
    def test_returns_raw_string(self, vault: Path, concept_note: str) -> None:
        """read_concept returns the complete raw note string (frontmatter + body)."""
        raw = read_concept(vault, "machine-learning")
        assert isinstance(raw, str)
        assert raw.startswith("---")
        fm, body = parse_frontmatter(raw)
        assert fm["type"] == "concept"
        assert fm["title"] == "Machine Learning"
        assert fm["description"] == "A field of AI."
        assert fm["tags"] == ["ai", "ml"]
        assert "## Summary" in body
        assert "ML is a subset of AI." in body

    def test_raw_matches_disk_content(self, vault: Path, concept_note: str) -> None:
        """The returned string is byte-identical to the file on disk."""
        raw = read_concept(vault, "machine-learning")
        disk = (vault / "notes" / "machine-learning.md").read_text(encoding="utf-8")
        assert raw == disk

    def test_slug_normalized(self, vault: Path, concept_note: str) -> None:
        """Non-canonical input slug is normalized before lookup."""
        raw = read_concept(vault, "Machine Learning!")
        fm, _ = parse_frontmatter(raw)
        assert fm["title"] == "Machine Learning"

    def test_missing_note_raises(self, vault: Path) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            read_concept(vault, "nonexistent")

    def test_missing_note_error_has_normalized_slug(self, vault: Path) -> None:
        with pytest.raises(ValueError, match="nonexistent-note"):
            read_concept(vault, "Nonexistent Note!")

    def test_moc_note_readable(self, vault: Path, ai_moc: str) -> None:
        raw = read_concept(vault, "ai")
        fm, _ = parse_frontmatter(raw)
        assert fm["type"] == "moc"
        assert fm["title"] == "Artificial Intelligence"

    def test_source_note_readable(self, vault: Path, source_note: str) -> None:
        raw = read_concept(vault, "expert-article")
        fm, body = parse_frontmatter(raw)
        assert fm["type"] == "source"
        assert "Original expert content here." in body


# ─── enrich_concept: section behavior ─────────────────────────────────────────

class TestEnrichSectionBehavior:
    def test_appends_to_existing_section(self, vault: Path, concept_note: str) -> None:
        enrich_concept(vault, "machine-learning", "Summary", "Also used in NLP.")
        fm, body = _read_parsed(vault, "machine-learning")
        assert "ML is a subset of AI." in body
        assert "Also used in NLP." in body

    def test_creates_heading_when_absent(self, vault: Path, concept_note: str) -> None:
        enrich_concept(vault, "machine-learning", "Examples", "Spam filters, recommendations.")
        fm, body = _read_parsed(vault, "machine-learning")
        assert "## Examples" in body
        assert "Spam filters, recommendations." in body

    def test_preserves_other_sections(self, vault: Path, concept_note: str) -> None:
        enrich_concept(vault, "machine-learning", "Summary", "Extra info.")
        fm, body = _read_parsed(vault, "machine-learning")
        assert "## Details" in body
        assert "Supervised, unsupervised, RL." in body

    def test_content_inserted_under_correct_section(self, vault: Path) -> None:
        """Content goes under the target section, not appended blindly at end."""
        create_concept(
            vault=vault, slug="ai", type="moc", title="AI", description="AI.",
            tags=["ai", "moc"], moc="root",
        )
        create_concept(
            vault=vault, slug="test-note", type="concept", title="Test",
            description="Test.", tags=["test"], moc="ai",
            body="## Summary\n\nSummary text.\n\n## Sources\n\nSource link.\n",
        )
        enrich_concept(vault, "test-note", "Summary", "Added to summary.")
        fm, body = _read_parsed(vault, "test-note")
        # "Added to summary." should appear before "## Sources"
        assert "Added to summary." in body
        assert body.index("Added to summary.") < body.index("## Sources")

    def test_multiple_enrichments_accumulate(self, vault: Path, concept_note: str) -> None:
        enrich_concept(vault, "machine-learning", "Summary", "First addition.")
        enrich_concept(vault, "machine-learning", "Summary", "Second addition.")
        fm, body = _read_parsed(vault, "machine-learning")
        assert "ML is a subset of AI." in body
        assert "First addition." in body
        assert "Second addition." in body

    def test_enrich_different_sections(self, vault: Path, concept_note: str) -> None:
        enrich_concept(vault, "machine-learning", "Summary", "Summary addition.")
        enrich_concept(vault, "machine-learning", "Details", "Details addition.")
        fm, body = _read_parsed(vault, "machine-learning")
        assert "Summary addition." in body
        assert "Details addition." in body


# ─── enrich_concept: source immutability ──────────────────────────────────────

class TestEnrichSourceImmutability:
    def test_source_note_rejected(self, vault: Path, source_note: str) -> None:
        with pytest.raises(ValueError, match="source.*immutable"):
            enrich_concept(vault, "expert-article", "Summary", "Trying to enrich.")

    def test_source_error_message_instructive(self, vault: Path, source_note: str) -> None:
        with pytest.raises(ValueError, match="cannot be enriched"):
            enrich_concept(vault, "expert-article", "Summary", "Nope.")

    def test_source_note_unchanged_on_rejection(self, vault: Path, source_note: str) -> None:
        """Source file must be byte-identical after failed enrich attempt."""
        before = (vault / "notes" / "expert-article.md").read_text()
        with pytest.raises(ValueError):
            enrich_concept(vault, "expert-article", "Summary", "Should not appear.")
        after = (vault / "notes" / "expert-article.md").read_text()
        assert before == after

    def test_concept_note_accepted(self, vault: Path, concept_note: str) -> None:
        """Non-source notes are accepted normally."""
        enrich_concept(vault, "machine-learning", "Summary", "This works.")
        fm, body = _read_parsed(vault, "machine-learning")
        assert "This works." in body

    def test_synthesis_note_accepted(self, vault: Path, ai_moc: str) -> None:
        """Synthesis notes can be enriched (not immutable)."""
        create_concept(
            vault=vault, slug="my-synthesis", type="synthesis", title="My Synthesis",
            description="A synthesis.", tags=["test"], moc="ai",
            body="## Summary\n\nSynthesis content.\n",
        )
        enrich_concept(vault, "my-synthesis", "Summary", "More synthesis.")
        fm, body = _read_parsed(vault, "my-synthesis")
        assert "More synthesis." in body


# ─── enrich_concept: timestamp update ─────────────────────────────────────────

class TestEnrichTimestamp:
    def test_updated_changes(self, vault: Path, concept_note: str) -> None:
        fm_before, _ = _read_parsed(vault, "machine-learning")
        time.sleep(1.1)  # ensure clock ticks (timestamp has second precision)
        enrich_concept(vault, "machine-learning", "Summary", "New info.")
        fm_after, _ = _read_parsed(vault, "machine-learning")
        assert fm_after["updated"] != fm_before["updated"]

    def test_created_unchanged(self, vault: Path, concept_note: str) -> None:
        fm_before, _ = _read_parsed(vault, "machine-learning")
        enrich_concept(vault, "machine-learning", "Summary", "New info.")
        fm_after, _ = _read_parsed(vault, "machine-learning")
        assert fm_after["created"] == fm_before["created"]

    def test_updated_is_server_clock(self, vault: Path, concept_note: str) -> None:
        """Timestamp comes from server clock, not argument."""
        before = utc_now_iso()
        enrich_concept(vault, "machine-learning", "Summary", "Content.")
        after = utc_now_iso()
        fm, _ = _read_parsed(vault, "machine-learning")
        assert before <= fm["updated"] <= after


# ─── enrich_concept: validation errors ────────────────────────────────────────

class TestEnrichValidation:
    def test_missing_note_raises(self, vault: Path) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            enrich_concept(vault, "nonexistent", "Summary", "Content.")

    def test_missing_note_slug_normalized(self, vault: Path) -> None:
        with pytest.raises(ValueError, match="nonexistent-note"):
            enrich_concept(vault, "Nonexistent Note!", "Summary", "Content.")

    def test_empty_section_raises(self, vault: Path, concept_note: str) -> None:
        with pytest.raises(ValueError, match="section.*non-empty"):
            enrich_concept(vault, "machine-learning", "", "Content.")

    def test_empty_content_raises(self, vault: Path, concept_note: str) -> None:
        with pytest.raises(ValueError, match="content.*non-empty"):
            enrich_concept(vault, "machine-learning", "Summary", "")

    def test_no_mutation_on_empty_section_error(self, vault: Path, concept_note: str) -> None:
        """File must be unchanged when section validation fails."""
        before = (vault / "notes" / "machine-learning.md").read_text()
        with pytest.raises(ValueError):
            enrich_concept(vault, "machine-learning", "", "Content.")
        after = (vault / "notes" / "machine-learning.md").read_text()
        assert before == after

    def test_no_mutation_on_empty_content_error(self, vault: Path, concept_note: str) -> None:
        """File must be unchanged when content validation fails."""
        before = (vault / "notes" / "machine-learning.md").read_text()
        with pytest.raises(ValueError):
            enrich_concept(vault, "machine-learning", "Summary", "")
        after = (vault / "notes" / "machine-learning.md").read_text()
        assert before == after


# ─── enrich_concept: git commit ───────────────────────────────────────────────

class TestEnrichCommit:
    def test_commit_message_format(self, vault: Path, concept_note: str) -> None:
        enrich_concept(vault, "machine-learning", "Summary", "Content.")
        result = subprocess.run(
            ["git", "log", "--oneline", "-1"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        assert "enrich: machine-learning Summary" in result.stdout

    def test_commit_message_with_new_section(self, vault: Path, concept_note: str) -> None:
        enrich_concept(vault, "machine-learning", "Examples", "Spam filters.")
        result = subprocess.run(
            ["git", "log", "--oneline", "-1"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        assert "enrich: machine-learning Examples" in result.stdout

    def test_exactly_one_commit_per_enrich(self, vault: Path, concept_note: str) -> None:
        """Each enrich produces exactly one commit."""
        result_before = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        count_before = int(result_before.stdout.strip())

        enrich_concept(vault, "machine-learning", "Summary", "Content.")

        result_after = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        count_after = int(result_after.stdout.strip())
        assert count_after == count_before + 1

    def test_no_commit_on_rejection(self, vault: Path, source_note: str) -> None:
        """Failed enrich (source immutability) must not produce a commit."""
        result_before = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        count_before = int(result_before.stdout.strip())

        with pytest.raises(ValueError):
            enrich_concept(vault, "expert-article", "Summary", "Nope.")

        result_after = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        count_after = int(result_after.stdout.strip())
        assert count_after == count_before

    def test_no_commit_on_validation_error(self, vault: Path, concept_note: str) -> None:
        """Failed enrich (empty section) must not produce a commit."""
        result_before = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        count_before = int(result_before.stdout.strip())

        with pytest.raises(ValueError):
            enrich_concept(vault, "machine-learning", "", "Content.")

        result_after = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        count_after = int(result_after.stdout.strip())
        assert count_after == count_before


# ─── Slice-2 repair: force + exists guard ─────────────────────────────────────

class TestForceExistsGuard:
    def test_force_rejects_existing_slug(self, vault: Path, ai_moc: str) -> None:
        """force=true bypasses similarity but must not overwrite an existing slug."""
        create_concept(
            vault=vault, slug="machine-learning", type="concept",
            title="Machine Learning", description="First.", tags=["ai"], moc="ai",
        )
        with pytest.raises(ValueError, match="already exists"):
            create_concept(
                vault=vault, slug="machine-learning", type="concept",
                title="ML", description="Overwrite attempt.", tags=["ai"], moc="ai",
                force=True,
            )

    def test_force_existing_slug_unchanged(self, vault: Path, ai_moc: str) -> None:
        """Original note content must survive a force+exists rejection."""
        create_concept(
            vault=vault, slug="machine-learning", type="concept",
            title="Machine Learning", description="Original.", tags=["ai"], moc="ai",
        )
        original = (vault / "notes" / "machine-learning.md").read_text()

        with pytest.raises(ValueError):
            create_concept(
                vault=vault, slug="machine-learning", type="concept",
                title="ML", description="Overwrite.", tags=["ai"], moc="ai",
                force=True,
            )

        assert (vault / "notes" / "machine-learning.md").read_text() == original

    def test_force_no_moc_mutation_on_exists_rejection(self, vault: Path, ai_moc: str) -> None:
        """MOC member list must not be updated when force+exists rejects."""
        create_concept(
            vault=vault, slug="machine-learning", type="concept",
            title="Machine Learning", description="First.", tags=["ai"], moc="ai",
        )
        moc_before = (vault / "notes" / "ai.md").read_text()

        with pytest.raises(ValueError):
            create_concept(
                vault=vault, slug="machine-learning", type="concept",
                title="ML", description="Overwrite.", tags=["ai"], moc="ai",
                force=True,
            )

        assert (vault / "notes" / "ai.md").read_text() == moc_before

    def test_force_still_works_for_new_slug(self, vault: Path, ai_moc: str) -> None:
        """force=true should still allow creation of genuinely new notes."""
        slug = create_concept(
            vault=vault, slug="new-concept", type="concept",
            title="New Concept", description="First.", tags=["ai"], moc="ai",
            force=True,
        )
        assert slug == "new-concept"
        assert (vault / "notes" / "new-concept.md").exists()

    def test_force_no_commit_on_exists_rejection(self, vault: Path, ai_moc: str) -> None:
        """Failed force+exists must not produce a commit."""
        create_concept(
            vault=vault, slug="machine-learning", type="concept",
            title="Machine Learning", description="First.", tags=["ai"], moc="ai",
        )
        result_before = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        count_before = int(result_before.stdout.strip())

        with pytest.raises(ValueError):
            create_concept(
                vault=vault, slug="machine-learning", type="concept",
                title="ML", description="Overwrite.", tags=["ai"], moc="ai",
                force=True,
            )

        result_after = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        count_after = int(result_after.stdout.strip())
        assert count_after == count_before


# ─── Slice-2 repair: MOC normalization ───────────────────────────────────────

class TestMOCNormalization:
    def test_moc_slug_case_insensitive(self, vault: Path) -> None:
        """MOC argument is normalized, so 'Root' finds 'root'."""
        slug = create_concept(
            vault=vault, slug="ai", type="moc",
            title="AI", description="AI MOC.", tags=["ai", "moc"], moc="Root",
        )
        assert slug == "ai"
        # The MOCs section should link to "root" (normalized), not "Root"
        content = (vault / "notes" / "ai.md").read_text()
        assert "[Root](root.md)" in content

    def test_moc_slug_spaces_normalized(self, vault: Path) -> None:
        """MOC arg 'my moc' normalizes to 'my-moc'."""
        create_concept(
            vault=vault, slug="my-moc", type="moc",
            title="My MOC", description="Test MOC.", tags=["moc"], moc="root",
        )
        slug = create_concept(
            vault=vault, slug="under-moc", type="concept",
            title="Under MOC", description="Test.", tags=["test"], moc="My MOC",
        )
        assert slug == "under-moc"


# ─── Integration: read + enrich round-trip ───────────────────────────────────

class TestIntegration:
    def test_full_enrich_workflow(self, vault: Path, ai_moc: str) -> None:
        """End-to-end: create → read → enrich → read → verify."""
        # Create
        create_concept(
            vault=vault, slug="test-note", type="concept", title="Test Note",
            description="Integration test.", tags=["test"], moc="ai",
            body="## Summary\n\nOriginal.\n",
        )

        # Read before enrich
        fm1, body1 = _read_parsed(vault, "test-note")
        assert "Original." in body1
        original_updated = fm1["updated"]

        time.sleep(1.1)  # ensure clock ticks (timestamp has second precision)

        # Enrich
        enrich_concept(vault, "test-note", "Summary", "Enriched content.")
        enrich_concept(vault, "test-note", "Details", "New section content.")

        # Read after enrich
        fm2, body2 = _read_parsed(vault, "test-note")
        assert "Original." in body2
        assert "Enriched content." in body2
        assert "## Details" in body2
        assert "New section content." in body2
        assert fm2["updated"] != original_updated
        assert fm2["created"] == fm1["created"]  # created never changes

    def test_enrich_then_query_still_works(self, vault: Path, ai_moc: str) -> None:
        """Enriched content is present in the file for later search."""
        create_concept(
            vault=vault, slug="test-note", type="concept", title="Test Note",
            description="Integration test.", tags=["test"], moc="ai",
            body="## Summary\n\nOriginal.\n",
        )
        enrich_concept(vault, "test-note", "Summary", "SpecificKeyword12345.")
        content = (vault / "notes" / "test-note.md").read_text()
        assert "SpecificKeyword12345." in content

    def test_enrich_preserves_frontmatter(self, vault: Path, concept_note: str) -> None:
        """All frontmatter fields survive enrichment."""
        fm_before, _ = _read_parsed(vault, "machine-learning")
        enrich_concept(vault, "machine-learning", "Summary", "New info.")
        fm_after, _ = _read_parsed(vault, "machine-learning")
        assert fm_after["type"] == fm_before["type"]
        assert fm_after["title"] == fm_before["title"]
        assert fm_after["description"] == fm_before["description"]
        assert fm_after["tags"] == fm_before["tags"]
        assert fm_after["created"] == fm_before["created"]

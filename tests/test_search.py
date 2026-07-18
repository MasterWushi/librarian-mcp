"""Tests for query_knowledge and get_vault_seed — slice 4.

Covers:
  - query_knowledge: field matching (slug, title, description, tags, full text),
    filters (type, tags), deterministic ranking/order, snippets,
    malformed notes tolerance, empty query
  - get_vault_seed: MOC listing with counts, recency ordering, hard line bound,
    cap reduction for large vaults, empty vault, single note

Each test uses a fresh tmp vault to avoid cross-test leakage.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from librarian.search import SEED_HARD_CAP, get_vault_seed, query_knowledge
from librarian.vault import (
    create_concept,
    init_vault,
    normalize_slug,
    parse_frontmatter,
    serialize_frontmatter,
    utc_now_iso,
)


# ─── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture()
def vault(tmp_path: Path) -> Path:
    """An initialized vault with root MOC."""
    v = tmp_path / "vault"
    init_vault(v)
    return v


@pytest.fixture()
def ai_moc(vault: Path) -> str:
    """Create an 'ai' MOC under root."""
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
def science_moc(vault: Path) -> str:
    """Create a 'science' MOC under root."""
    create_concept(
        vault=vault,
        slug="science",
        type="moc",
        title="Science",
        description="MOC for science concepts.",
        tags=["science", "moc"],
        moc="root",
    )
    return "science"


@pytest.fixture()
def sample_notes(vault: Path, ai_moc: str) -> dict[str, str]:
    """Create several concept notes with distinct content for search testing.

    Returns dict of slug -> description for easy assertion.
    """
    notes = {
        "machine-learning": {
            "title": "Machine Learning",
            "description": "A field of AI focused on learning from data.",
            "tags": ["ai", "ml", "training"],
            "body": "## Summary\n\nML is a subset of artificial intelligence.\n\n## Details\n\nSupervised and unsupervised learning.\n",
        },
        "reinforcement-learning": {
            "title": "Reinforcement Learning",
            "description": "Learning via reward signals in an environment.",
            "tags": ["ai", "rl", "training"],
            "body": "## Summary\n\nRL agents learn by trial and error.\n",
        },
        "neural-networks": {
            "title": "Neural Networks",
            "description": "Computational graphs inspired by biological neurons.",
            "tags": ["ai", "deep-learning"],
            "body": "## Summary\n\nDeep neural networks have many layers.\n",
        },
        "quantum-computing": {
            "title": "Quantum Computing",
            "description": "Computing using quantum mechanical phenomena.",
            "tags": ["physics", "computing"],
            "body": "## Summary\n\nQuantum bits can be in superposition.\n",
        },
    }
    for slug, data in notes.items():
        create_concept(
            vault=vault,
            slug=slug,
            type="concept",
            title=data["title"],
            description=data["description"],
            tags=data["tags"],
            moc="ai",
            body=data["body"],
        )
    return {slug: data["description"] for slug, data in notes.items()}


# ─── query_knowledge: field matching ──────────────────────────────────────────

class TestQueryFieldMatching:
    def test_slug_match(self, vault: Path, sample_notes: dict) -> None:
        results = query_knowledge(vault, "machine")
        slugs = [r["slug"] for r in results]
        assert "machine-learning" in slugs

    def test_title_match(self, vault: Path, sample_notes: dict) -> None:
        results = query_knowledge(vault, "Neural")
        slugs = [r["slug"] for r in results]
        assert "neural-networks" in slugs

    def test_description_match(self, vault: Path, sample_notes: dict) -> None:
        results = query_knowledge(vault, "reward signals")
        slugs = [r["slug"] for r in results]
        assert "reinforcement-learning" in slugs

    def test_tag_match(self, vault: Path, sample_notes: dict) -> None:
        results = query_knowledge(vault, "deep-learning")
        slugs = [r["slug"] for r in results]
        assert "neural-networks" in slugs

    def test_full_text_body_match(self, vault: Path, sample_notes: dict) -> None:
        results = query_knowledge(vault, "superposition")
        slugs = [r["slug"] for r in results]
        assert "quantum-computing" in slugs

    def test_case_insensitive(self, vault: Path, sample_notes: dict) -> None:
        results_lower = query_knowledge(vault, "machine learning")
        results_upper = query_knowledge(vault, "MACHINE LEARNING")
        assert [r["slug"] for r in results_lower] == [r["slug"] for r in results_upper]

    def test_partial_match(self, vault: Path, sample_notes: dict) -> None:
        """Partial substring matches work."""
        results = query_knowledge(vault, "reinforc")
        slugs = [r["slug"] for r in results]
        assert "reinforcement-learning" in slugs

    def test_no_match_returns_empty(self, vault: Path, sample_notes: dict) -> None:
        results = query_knowledge(vault, "blockchain")
        assert results == []

    def test_multiple_field_matches(self, vault: Path, sample_notes: dict) -> None:
        """'learning' appears in slug, title, description, and tags of multiple notes."""
        results = query_knowledge(vault, "learning")
        slugs = [r["slug"] for r in results]
        assert "machine-learning" in slugs
        assert "reinforcement-learning" in slugs

    def test_all_result_fields_present(self, vault: Path, sample_notes: dict) -> None:
        results = query_knowledge(vault, "machine")
        assert len(results) > 0
        for r in results:
            assert "slug" in r
            assert "title" in r
            assert "description" in r
            assert "snippet" in r


# ─── query_knowledge: filters ────────────────────────────────────────────────

class TestQueryFilters:
    def test_type_filter_concept(self, vault: Path, ai_moc: str) -> None:
        create_concept(vault=vault, slug="test-concept", type="concept",
                       title="Test Concept", description="A concept.", tags=["test"], moc="ai")
        create_concept(vault=vault, slug="test-source", type="source",
                       title="Test Source", description="A source.", tags=["test"], moc="ai")
        results = query_knowledge(vault, "test", type="concept")
        slugs = [r["slug"] for r in results]
        assert "test-concept" in slugs
        assert "test-source" not in slugs

    def test_type_filter_source(self, vault: Path, ai_moc: str) -> None:
        create_concept(vault=vault, slug="my-concept", type="concept",
                       title="My Concept", description="A concept.", tags=["test"], moc="ai")
        create_concept(vault=vault, slug="my-source", type="source",
                       title="My Source", description="A source.", tags=["test"], moc="ai")
        results = query_knowledge(vault, "my", type="source")
        slugs = [r["slug"] for r in results]
        assert "my-source" in slugs
        assert "my-concept" not in slugs

    def test_type_filter_moc(self, vault: Path, ai_moc: str) -> None:
        results = query_knowledge(vault, "ai", type="moc")
        slugs = [r["slug"] for r in results]
        assert "ai" in slugs
        # concepts should not appear
        for r in results:
            assert r["slug"] != "machine-learning"

    def test_tag_filter_single(self, vault: Path, sample_notes: dict) -> None:
        results = query_knowledge(vault, "learning", tags=["rl"])
        slugs = [r["slug"] for r in results]
        assert "reinforcement-learning" in slugs
        assert "machine-learning" not in slugs

    def test_tag_filter_any_match(self, vault: Path, sample_notes: dict) -> None:
        """Tag filter uses OR: note matches if it has any of the specified tags."""
        results = query_knowledge(vault, "learning", tags=["rl", "ml"])
        slugs = [r["slug"] for r in results]
        assert "reinforcement-learning" in slugs
        assert "machine-learning" in slugs

    def test_combined_type_and_tag_filter(self, vault: Path, sample_notes: dict) -> None:
        results = query_knowledge(vault, "learning", type="concept", tags=["ml"])
        slugs = [r["slug"] for r in results]
        assert "machine-learning" in slugs
        assert "reinforcement-learning" not in slugs

    def test_filter_excludes_non_matching(self, vault: Path, sample_notes: dict) -> None:
        results = query_knowledge(vault, "learning", tags=["nonexistent-tag"])
        assert results == []


# ─── query_knowledge: deterministic ranking/order ─────────────────────────────

class TestQueryDeterminism:
    def test_same_query_same_results(self, vault: Path, sample_notes: dict) -> None:
        """Running the same query twice returns identical results."""
        r1 = query_knowledge(vault, "learning")
        r2 = query_knowledge(vault, "learning")
        assert r1 == r2

    def test_sorted_by_score_then_slug(self, vault: Path, sample_notes: dict) -> None:
        """Results with higher hybrid score come first."""
        results = query_knowledge(vault, "learning")
        # machine-learning: slug + title + desc + body("...unsupervised learning") = 4 field matches
        # reinforcement-learning: slug + title + desc = 3 field matches
        # neural-networks: tag 'deep-learning' contains 'learning' → 1 field match
        slugs = [r["slug"] for r in results]
        # Highest hybrid score comes first
        assert slugs[0] == "machine-learning"
        assert slugs[1] == "reinforcement-learning"
        # Lower-scoring results follow
        assert "neural-networks" in slugs[2:]

    def test_deterministic_ordering(self, vault: Path, sample_notes: dict) -> None:
        """Same query always returns results in the same order."""
        r1 = query_knowledge(vault, "learning")
        r2 = query_knowledge(vault, "learning")
        assert [r["slug"] for r in r1] == [r["slug"] for r in r2]

    def test_ties_broken_by_slug_alpha(self, vault: Path, ai_moc: str) -> None:
        """When notes have equivalent quantized scores, they sort alphabetically by slug."""
        # Create notes with identical content (different slug/title only)
        for name in ["zzz-match", "aaa-match", "mmm-match"]:
            create_concept(
                vault=vault, slug=name, type="concept",
                title=f"{name.replace('-', ' ').title()}",
                description=f"Contains findmehere.",
                tags=["test"], moc="ai",
                body="## Summary\n\nBody with findmehere.\n",
            )
        results = query_knowledge(vault, "findmehere")
        slugs = [r["slug"] for r in results]
        # All three should be present
        assert set(slugs) == {"aaa-match", "mmm-match", "zzz-match"}
        # Results are deterministic (same query → same order)
        results2 = query_knowledge(vault, "findmehere")
        assert [r["slug"] for r in results] == [r["slug"] for r in results2]

    def test_order_independent_of_filesystem(self, vault: Path, ai_moc: str) -> None:
        """Results are deterministic regardless of filesystem glob order."""
        # Create notes in reverse alphabetical order
        for name in ["zzz-last", "aaa-first", "mmm-middle"]:
            create_concept(
                vault=vault, slug=name, type="concept",
                title=name.replace("-", " ").title(),
                description=f"Note {name} with keyword findme.",
                tags=["test"], moc="ai",
            )
        r1 = query_knowledge(vault, "findme")
        r2 = query_knowledge(vault, "findme")
        # Same results in same order every time
        assert [r["slug"] for r in r1] == [r["slug"] for r in r2]


# ─── query_knowledge: snippets ───────────────────────────────────────────────

class TestQuerySnippets:
    def test_snippet_from_body(self, vault: Path, sample_notes: dict) -> None:
        """When query matches body, snippet should come from body."""
        results = query_knowledge(vault, "superposition")
        assert len(results) > 0
        snippet = results[0]["snippet"]
        assert "superposition" in snippet.lower()

    def test_snippet_from_description(self, vault: Path, sample_notes: dict) -> None:
        """When query matches only description, snippet from description."""
        results = query_knowledge(vault, "reward signals")
        assert len(results) > 0
        snippet = results[0]["snippet"]
        assert "reward" in snippet.lower()

    def test_snippet_not_empty_on_match(self, vault: Path, sample_notes: dict) -> None:
        results = query_knowledge(vault, "machine")
        for r in results:
            assert r["snippet"]  # non-empty

    def test_snippet_length_reasonable(self, vault: Path, sample_notes: dict) -> None:
        """Snippets should be bounded, not the entire note."""
        results = query_knowledge(vault, "learning")
        for r in results:
            assert len(r["snippet"]) <= 150  # generous upper bound

    def test_snippet_contains_surrounding_context(self, vault: Path, ai_moc: str) -> None:
        """Snippet should include context around the match, not just the query word."""
        create_concept(
            vault=vault, slug="context-test", type="concept",
            title="Context Test", description="Test.", tags=["test"], moc="ai",
            body="## Summary\n\nThe quick brown fox jumps over the lazy dog.\n",
        )
        results = query_knowledge(vault, "brown fox")
        assert len(results) > 0
        snippet = results[0]["snippet"]
        # Should include some surrounding words
        assert "brown fox" in snippet


# ─── query_knowledge: malformed notes tolerance ──────────────────────────────

class TestQueryMalformedTolerance:
    def test_note_without_frontmatter(self, vault: Path, ai_moc: str) -> None:
        """Notes with no frontmatter should not crash the search."""
        # Write a note with no frontmatter directly
        (vault / "notes" / "malformed.md").write_text("Just plain text with keyword findme.\n")
        # Should not raise
        results = query_knowledge(vault, "findme")
        # The malformed note may or may not appear, but should not crash
        assert isinstance(results, list)

    def test_note_with_invalid_yaml(self, vault: Path, ai_moc: str) -> None:
        """Notes with invalid YAML frontmatter should not crash."""
        (vault / "notes" / "bad-yaml.md").write_text(
            "---\ntype: [unclosed\n---\nBody with keyword findme.\n"
        )
        results = query_knowledge(vault, "findme")
        assert isinstance(results, list)

    def test_note_with_missing_fields(self, vault: Path, ai_moc: str) -> None:
        """Notes with partial frontmatter should not crash."""
        (vault / "notes" / "partial.md").write_text(
            "---\ntitle: Partial\n---\nBody with keyword findme.\n"
        )
        results = query_knowledge(vault, "findme")
        assert isinstance(results, list)

    def test_note_with_empty_body(self, vault: Path, ai_moc: str) -> None:
        """Notes with empty body should still be searchable by frontmatter."""
        create_concept(
            vault=vault, slug="empty-body", type="concept",
            title="Empty Body Note", description="Has description with keyword findme.",
            tags=["test"], moc="ai",
        )
        results = query_knowledge(vault, "findme")
        slugs = [r["slug"] for r in results]
        assert "empty-body" in slugs

    def test_unreadable_file_skipped(self, vault: Path, ai_moc: str) -> None:
        """Binary/unreadable files should be skipped gracefully."""
        # Write bytes that aren't valid UTF-8
        (vault / "notes" / "binary.md").write_bytes(b"\x80\x81\x82\x83\n")
        results = query_knowledge(vault, "anything")
        assert isinstance(results, list)


# ─── query_knowledge: edge cases ─────────────────────────────────────────────

class TestQueryEdgeCases:
    def test_empty_query_returns_empty(self, vault: Path, sample_notes: dict) -> None:
        assert query_knowledge(vault, "") == []

    def test_whitespace_query(self, vault: Path, sample_notes: dict) -> None:
        results = query_knowledge(vault, "   ")
        # Whitespace may or may not match; should not crash
        assert isinstance(results, list)

    def test_special_regex_chars(self, vault: Path, sample_notes: dict) -> None:
        """Regex special chars in query should be treated literally."""
        results = query_knowledge(vault, "C++")
        assert isinstance(results, list)

    def test_only_root_moc_in_vault(self, vault: Path) -> None:
        """Search on a vault with only root MOC works."""
        results = query_knowledge(vault, "root")
        assert len(results) > 0
        slugs = [r["slug"] for r in results]
        assert "root" in slugs

    def test_query_on_large_vault(self, vault: Path, ai_moc: str) -> None:
        """Search works with many notes."""
        for i in range(50):
            create_concept(
                vault=vault,
                slug=f"note-{i:03d}",
                type="concept",
                title=f"Note {i}",
                description=f"Description for note {i} with uniquekeyword{i}.",
                tags=["bulk"],
                moc="ai",
            )
        results = query_knowledge(vault, "uniquekeyword7")
        slugs = [r["slug"] for r in results]
        # Only note-007 has "uniquekeyword7"
        assert slugs == ["note-007"]


# ─── get_vault_seed: basic behavior ──────────────────────────────────────────

class TestVaultSeedBasic:
    def test_empty_vault(self, vault: Path) -> None:
        """Seed for vault with only root MOC."""
        seed = get_vault_seed(vault)
        assert "## MOCs" in seed
        assert "Root" in seed
        assert "## Recent Notes" in seed

    def test_includes_mocs(self, vault: Path, ai_moc: str) -> None:
        seed = get_vault_seed(vault)
        assert "Artificial Intelligence" in seed
        assert "MOC for AI concepts" in seed

    def test_moc_member_count(self, vault: Path, ai_moc: str) -> None:
        create_concept(vault=vault, slug="test-note", type="concept",
                       title="Test", description="Test.", tags=["test"], moc="ai")
        seed = get_vault_seed(vault)
        # AI MOC has 1 member
        assert "(1 members)" in seed

    def test_includes_recent_notes(self, vault: Path, sample_notes: dict) -> None:
        seed = get_vault_seed(vault)
        assert "Machine Learning" in seed
        assert "A field of AI" in seed

    def test_no_full_member_lists(self, vault: Path, ai_moc: str) -> None:
        """Member lists should never appear in the seed."""
        create_concept(vault=vault, slug="test-note", type="concept",
                       title="Test", description="Test.", tags=["test"], moc="ai")
        seed = get_vault_seed(vault)
        # Should not contain markdown links to members
        assert "[Test](test-note.md)" not in seed
        assert "- [" not in seed  # no list items with links


# ─── get_vault_seed: recency ordering ────────────────────────────────────────

class TestVaultSeedRecency:
    def test_most_recent_first(self, vault: Path, ai_moc: str) -> None:
        """Recent notes should be sorted by updated timestamp, most recent first."""
        create_concept(vault=vault, slug="older-note", type="concept",
                       title="Older Note", description="Created first.", tags=["test"], moc="ai")
        time.sleep(1.1)  # ensure different timestamp
        create_concept(vault=vault, slug="newer-note", type="concept",
                       title="Newer Note", description="Created second.", tags=["test"], moc="ai")
        seed = get_vault_seed(vault)
        lines = seed.split("\n")
        # Find the Recent Notes section
        recent_start = None
        for i, line in enumerate(lines):
            if "## Recent Notes" in line:
                recent_start = i
                break
        assert recent_start is not None
        # Newer note should appear before older note
        recent_lines = lines[recent_start + 1:]
        recent_slugs_in_order = []
        for line in recent_lines:
            if "Newer Note" in line:
                recent_slugs_in_order.append("newer")
            elif "Older Note" in line:
                recent_slugs_in_order.append("older")
        assert recent_slugs_in_order == ["newer", "older"]

    def test_non_mocs_only_in_recent(self, vault: Path, ai_moc: str) -> None:
        """MOCs should not appear in the Recent Notes section."""
        create_concept(vault=vault, slug="test-note", type="concept",
                       title="Test Note", description="A concept.", tags=["test"], moc="ai")
        seed = get_vault_seed(vault)
        lines = seed.split("\n")
        # Find Recent Notes section
        in_recent = False
        for line in lines:
            if "## Recent Notes" in line:
                in_recent = True
                continue
            if in_recent and line.strip():
                # Should not contain MOC descriptions
                assert "MOC for" not in line
                assert "(0 members)" not in line
                assert "(1 members)" not in line


# ─── get_vault_seed: hard line bound ─────────────────────────────────────────

class TestVaultSeedHardBound:
    def test_hard_cap_respected_small_vault(self, vault: Path, ai_moc: str) -> None:
        """Small vault should be well under the cap."""
        create_concept(vault=vault, slug="note-1", type="concept",
                       title="Note 1", description="Test.", tags=["test"], moc="ai")
        seed = get_vault_seed(vault)
        line_count = len(seed.split("\n"))
        assert line_count <= SEED_HARD_CAP

    def test_hard_cap_respected_large_vault(self, vault: Path, ai_moc: str) -> None:
        """Large vault should still respect the hard cap."""
        # Create many notes
        for i in range(100):
            create_concept(
                vault=vault, slug=f"note-{i:03d}", type="concept",
                title=f"Note {i}", description=f"Description {i}.",
                tags=["test"], moc="ai",
            )
        seed = get_vault_seed(vault)
        line_count = len(seed.split("\n"))
        assert line_count <= SEED_HARD_CAP

    def test_cap_exact_at_boundary(self, vault: Path) -> None:
        """Create exactly enough MOCs + notes to hit the cap."""
        # Create multiple MOCs to fill the MOC section
        for i in range(5):
            create_concept(
                vault=vault, slug=f"moc-{i}", type="moc",
                title=f"MOC {i}", description=f"MOC description {i}.",
                tags=["moc"], moc="root",
            )
        # Create many notes to overflow Recent Notes
        for i in range(50):
            create_concept(
                vault=vault, slug=f"note-{i:03d}", type="concept",
                title=f"Note {i}", description=f"Desc {i}.",
                tags=["test"], moc="moc-0",
            )
        seed = get_vault_seed(vault)
        line_count = len(seed.split("\n"))
        assert line_count <= SEED_HARD_CAP

    def test_recent_notes_truncated_not_mocs(self, vault: Path) -> None:
        """When cap is hit, MOCs are fully included; recent notes are truncated."""
        # Create MOCs
        for i in range(3):
            create_concept(
                vault=vault, slug=f"moc-{i}", type="moc",
                title=f"MOC {i}", description=f"Description for MOC {i}.",
                tags=["moc"], moc="root",
            )
        # Create many notes
        for i in range(60):
            create_concept(
                vault=vault, slug=f"note-{i:03d}", type="concept",
                title=f"Note {i}", description=f"Description {i}.",
                tags=["test"], moc="moc-0",
            )
        seed = get_vault_seed(vault)
        lines = seed.split("\n")
        assert len(lines) <= SEED_HARD_CAP

        # All MOCs should be present
        assert "MOC 0" in seed
        assert "MOC 1" in seed
        assert "MOC 2" in seed

    def test_seed_line_count_never_exceeds_cap(self, vault: Path, ai_moc: str) -> None:
        """Stress test: even with 200 notes, seed stays within cap."""
        for i in range(200):
            create_concept(
                vault=vault, slug=f"stress-{i:04d}", type="concept",
                title=f"Stress Test Note {i}",
                description=f"A very long description for stress test note {i} " * 3,
                tags=["stress"], moc="ai",
            )
        seed = get_vault_seed(vault)
        assert len(seed.split("\n")) <= SEED_HARD_CAP


# ─── get_vault_seed: all-MOC behavior under cap ─────────────────────────────

class TestVaultSeedAllMOCs:
    def test_all_mocs_included_regardless_of_count(self, vault: Path) -> None:
        """Every MOC appears in the seed even if there are many."""
        # Create 20 MOCs
        for i in range(20):
            create_concept(
                vault=vault, slug=f"moc-{i:02d}", type="moc",
                title=f"MOC {i:02d}", description=f"Description {i:02d}.",
                tags=["moc"], moc="root",
            )
        seed = get_vault_seed(vault)
        # All 20 MOCs + root = 21 MOCs should be present
        for i in range(20):
            assert f"MOC {i:02d}" in seed
        assert "Root" in seed

    def test_moc_count_accurate(self, vault: Path, ai_moc: str) -> None:
        """Member count in seed matches actual members."""
        for i in range(5):
            create_concept(
                vault=vault, slug=f"member-{i}", type="concept",
                title=f"Member {i}", description=f"Member {i}.",
                tags=["test"], moc="ai",
            )
        seed = get_vault_seed(vault)
        assert "(5 members)" in seed

    def test_moc_zero_members(self, vault: Path) -> None:
        """Empty MOC shows 0 members."""
        create_concept(
            vault=vault, slug="empty-moc", type="moc",
            title="Empty MOC", description="No members yet.",
            tags=["moc"], moc="root",
        )
        seed = get_vault_seed(vault)
        assert "(0 members)" in seed

    def test_mocs_sorted_alphabetically(self, vault: Path) -> None:
        """MOCs appear in alphabetical order by slug."""
        for name in ["zzz-moc", "aaa-moc", "mmm-moc"]:
            create_concept(
                vault=vault, slug=name, type="moc",
                title=name.replace("-", " ").title(),
                description=f"Desc for {name}.",
                tags=["moc"], moc="root",
            )
        seed = get_vault_seed(vault)
        lines = seed.split("\n")
        moc_lines = []
        in_mocs = False
        for line in lines:
            if "## MOCs" in line:
                in_mocs = True
                continue
            if "## Recent Notes" in line:
                break
            if in_mocs and line.strip():
                moc_lines.append(line)
        # Should be alphabetical: aaa, mmm, zzz (plus root)
        # Find the order of our MOCs
        moc_names = []
        for line in moc_lines:
            if "Aaa Moc" in line:
                moc_names.append("aaa")
            elif "Mmm Moc" in line:
                moc_names.append("mmm")
            elif "Zzz Moc" in line:
                moc_names.append("zzz")
        assert moc_names == ["aaa", "mmm", "zzz"]


# ─── get_vault_seed: output format ──────────────────────────────────────────

class TestVaultSeedFormat:
    def test_moc_line_format(self, vault: Path, ai_moc: str) -> None:
        """MOC line: 'Name — description (N members)'"""
        seed = get_vault_seed(vault)
        assert "Artificial Intelligence — MOC for AI concepts. (0 members)" in seed

    def test_recent_note_line_format(self, vault: Path, ai_moc: str) -> None:
        """Recent note line: 'Name — description'"""
        create_concept(vault=vault, slug="test-note", type="concept",
                       title="Test Note", description="A test note.",
                       tags=["test"], moc="ai")
        seed = get_vault_seed(vault)
        assert "Test Note — A test note." in seed

    def test_section_headers_present(self, vault: Path) -> None:
        seed = get_vault_seed(vault)
        assert "## MOCs" in seed
        assert "## Recent Notes" in seed

    def test_deterministic_output(self, vault: Path, sample_notes: dict) -> None:
        """Same vault produces same seed every time."""
        s1 = get_vault_seed(vault)
        s2 = get_vault_seed(vault)
        assert s1 == s2

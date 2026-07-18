"""Tests for create_concept — slice 2.

Every invariant from spec §3 (create_concept) and spec §5 is tested through
the public tool API: validation, MOC checks, near-dedup, bidirectional wiring,
auto-commit.

Each test uses a fresh tmp vault to avoid cross-test leakage.
"""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

import pytest

from librarian.linkgraph import append_member_link, parse_member_links
from librarian.vault import (
    create_concept,
    find_near_duplicates,
    init_vault,
    list_notes,
    normalize_slug,
    parse_frontmatter,
    validate_frontmatter,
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


# ─── linkgraph helpers ────────────────────────────────────────────────────────

class TestParseMemberLinks:
    def test_empty_body(self) -> None:
        assert parse_member_links("") == []

    def test_no_members_heading(self) -> None:
        assert parse_member_links("## Summary\n\nSome text.\n") == []

    def test_empty_members_section(self) -> None:
        assert parse_member_links("## Members\n") == []

    def test_single_member(self) -> None:
        body = "## Members\n\n- [Machine Learning](machine-learning.md)\n"
        assert parse_member_links(body) == ["machine-learning"]

    def test_multiple_members(self) -> None:
        body = (
            "## Members\n\n"
            "- [Machine Learning](machine-learning.md)\n"
            "- [Deep Learning](deep-learning.md)\n"
        )
        assert parse_member_links(body) == ["machine-learning", "deep-learning"]

    def test_stops_at_next_heading(self) -> None:
        body = (
            "## Members\n\n"
            "- [Concept A](concept-a.md)\n"
            "\n"
            "## Notes\n\nSome other content.\n"
        )
        assert parse_member_links(body) == ["concept-a"]

    def test_ignores_non_link_lines(self) -> None:
        body = (
            "## Members\n\n"
            "- [Real Link](real-link.md)\n"
            "Some commentary text.\n"
            "- [Another](another.md)\n"
        )
        assert parse_member_links(body) == ["real-link", "another"]


class TestAppendMemberLink:
    def test_to_empty_body(self) -> None:
        result = append_member_link("", "My Concept", "my-concept")
        assert "## Members" in result
        assert "- [My Concept](my-concept.md)" in result

    def test_to_body_without_members_heading(self) -> None:
        body = "## Summary\n\nSome content.\n"
        result = append_member_link(body, "New Note", "new-note")
        assert "## Members" in result
        assert "- [New Note](new-note.md)" in result
        assert "## Summary" in result  # existing content preserved

    def test_to_existing_empty_members(self) -> None:
        body = "## Members\n"
        result = append_member_link(body, "Concept", "concept")
        assert "- [Concept](concept.md)" in result

    def test_appends_after_existing_members(self) -> None:
        body = "## Members\n\n- [Existing](existing.md)\n"
        result = append_member_link(body, "New", "new")
        assert "- [Existing](existing.md)" in result
        assert "- [New](new.md)" in result

    def test_preserves_content_after_members(self) -> None:
        body = "## Members\n\n- [A](a.md)\n\n## Notes\n\nSome notes.\n"
        result = append_member_link(body, "B", "b")
        assert "- [B](b.md)" in result
        assert "## Notes" in result
        assert "Some notes." in result


# ─── list_notes ───────────────────────────────────────────────────────────────

class TestListNotes:
    def test_empty_vault_has_only_root(self, vault: Path) -> None:
        notes = list_notes(vault)
        slugs = [s for s, _ in notes]
        assert slugs == ["root"]

    def test_lists_created_notes(self, vault: Path, ai_moc: str) -> None:
        notes = list_notes(vault)
        slugs = sorted(s for s, _ in notes)
        assert "root" in slugs
        assert "ai" in slugs

    def test_returns_frontmatter(self, vault: Path, ai_moc: str) -> None:
        notes = dict(list_notes(vault))
        assert notes["ai"]["type"] == "moc"
        assert notes["ai"]["title"] == "Artificial Intelligence"


# ─── find_near_duplicates ─────────────────────────────────────────────────────

class TestFindNearDuplicates:
    def test_no_dupes_in_fresh_vault(self, vault: Path) -> None:
        assert find_near_duplicates(vault, "machine-learning", "ML", ["ai"]) == []

    def test_exact_slug_match(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="machine-learning",
            type="concept",
            title="Machine Learning",
            description="A field of AI.",
            tags=["ai", "ml"],
            moc="ai",
            force=True,
        )
        dupes = find_near_duplicates(vault, "machine-learning", "Different Title", ["other"])
        assert "machine-learning" in dupes

    def test_exact_title_match(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="ml-basics",
            type="concept",
            title="Machine Learning",
            description="Basics of ML.",
            tags=["ai"],
            moc="ai",
            force=True,
        )
        dupes = find_near_duplicates(vault, "other-slug", "Machine Learning", ["ai"])
        assert "ml-basics" in dupes

    def test_similar_slug(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="machine-learning",
            type="concept",
            title="Machine Learning",
            description="A field.",
            tags=["ai"],
            moc="ai",
            force=True,
        )
        # Edit distance of 1 from "machine-learning"
        dupes = find_near_duplicates(vault, "machine-learnig", "X", ["other"])
        assert "machine-learning" in dupes

    def test_tag_overlap_with_similar_title(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="neural-networks",
            type="concept",
            title="Neural Networks",
            description="Networks of neurons.",
            tags=["ai", "deep-learning", "ml"],
            moc="ai",
            force=True,
        )
        # "Neural Network" vs "Neural Networks" = edit distance 1, 2+ shared tags
        dupes = find_near_duplicates(
            vault, "neural-net", "Neural Network", ["ai", "deep-learning", "ml"]
        )
        assert "neural-networks" in dupes

    def test_no_false_positive_on_different_content(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="machine-learning",
            type="concept",
            title="Machine Learning",
            description="A field.",
            tags=["ai"],
            moc="ai",
            force=True,
        )
        dupes = find_near_duplicates(vault, "quantum-computing", "Quantum Computing", ["physics"])
        assert dupes == []


# ─── create_concept: basic creation ───────────────────────────────────────────

class TestCreateConceptBasic:
    def test_creates_note_file(self, vault: Path, ai_moc: str) -> None:
        slug = create_concept(
            vault=vault,
            slug="machine-learning",
            type="concept",
            title="Machine Learning",
            description="A field of AI.",
            tags=["ai", "ml"],
            moc="ai",
        )
        assert slug == "machine-learning"
        assert (vault / "notes" / "machine-learning.md").exists()

    def test_frontmatter_is_valid(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="test-concept",
            type="concept",
            title="Test",
            description="A test.",
            tags=["test"],
            moc="ai",
        )
        content = (vault / "notes" / "test-concept.md").read_text()
        fm, _ = parse_frontmatter(content)
        assert validate_frontmatter(fm) == []
        assert fm["type"] == "concept"
        assert fm["title"] == "Test"
        assert fm["description"] == "A test."
        assert fm["tags"] == ["test"]
        assert fm["created"].endswith("Z")
        assert fm["updated"].endswith("Z")

    def test_slug_normalized(self, vault: Path, ai_moc: str) -> None:
        slug = create_concept(
            vault=vault,
            slug="Machine Learning!",
            type="concept",
            title="Machine Learning",
            description="A field.",
            tags=["ai"],
            moc="ai",
        )
        assert slug == "machine-learning"
        assert (vault / "notes" / "machine-learning.md").exists()

    def test_body_preserved(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="test-body",
            type="concept",
            title="Test Body",
            description="Has body.",
            tags=["test"],
            moc="ai",
            body="## Summary\n\nMy content here.\n",
        )
        content = (vault / "notes" / "test-body.md").read_text()
        _, body = parse_frontmatter(content)
        assert "My content here." in body

    def test_source_field_optional(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="with-source",
            type="concept",
            title="With Source",
            description="Has source.",
            tags=["test"],
            moc="ai",
            source="some-article",
        )
        content = (vault / "notes" / "with-source.md").read_text()
        fm, _ = parse_frontmatter(content)
        assert fm["source"] == "some-article"

    def test_no_source_when_absent(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="no-source",
            type="concept",
            title="No Source",
            description="No source field.",
            tags=["test"],
            moc="ai",
        )
        content = (vault / "notes" / "no-source.md").read_text()
        fm, _ = parse_frontmatter(content)
        assert "source" not in fm


# ─── create_concept: auto-commit ─────────────────────────────────────────────

class TestCreateConceptCommit:
    def test_auto_commit_message(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="test-commit",
            type="concept",
            title="Test Commit",
            description="Check commit.",
            tags=["test"],
            moc="ai",
        )
        result = subprocess.run(
            ["git", "log", "--oneline", "-1"],
            cwd=vault,
            capture_output=True,
            text=True,
            check=True,
        )
        assert "create: test-commit" in result.stdout

    def test_commit_includes_moc_change(self, vault: Path, ai_moc: str) -> None:
        """Both the note and the MOC update are in one atomic commit."""
        create_concept(
            vault=vault,
            slug="atomic-test",
            type="concept",
            title="Atomic",
            description="Atomic commit test.",
            tags=["test"],
            moc="ai",
        )
        # The MOC's file should have been updated and committed
        result = subprocess.run(
            ["git", "log", "--oneline", "-1"],
            cwd=vault,
            capture_output=True,
            text=True,
            check=True,
        )
        assert "create: atomic-test" in result.stdout

        # Verify the MOC was actually updated (not just the note)
        moc_content = (vault / "notes" / "ai.md").read_text()
        assert "atomic-test" in moc_content


# ─── create_concept: validation errors ────────────────────────────────────────

class TestCreateConceptValidation:
    def test_invalid_type(self, vault: Path) -> None:
        with pytest.raises(ValueError, match="type must be one of"):
            create_concept(
                vault=vault,
                slug="bad",
                type="article",
                title="Bad",
                description="Invalid type.",
                tags=["test"],
                moc="root",
            )

    def test_empty_title(self, vault: Path) -> None:
        with pytest.raises(ValueError, match="title"):
            create_concept(
                vault=vault,
                slug="bad",
                type="concept",
                title="",
                description="No title.",
                tags=["test"],
                moc="root",
            )

    def test_empty_description(self, vault: Path) -> None:
        with pytest.raises(ValueError, match="description"):
            create_concept(
                vault=vault,
                slug="bad",
                type="concept",
                title="Bad",
                description="",
                tags=["test"],
                moc="root",
            )

    def test_empty_tags(self, vault: Path) -> None:
        with pytest.raises(ValueError, match="tags"):
            create_concept(
                vault=vault,
                slug="bad",
                type="concept",
                title="Bad",
                description="No tags.",
                tags=[],
                moc="root",
            )

    def test_tags_not_a_list(self, vault: Path) -> None:
        with pytest.raises(ValueError, match="tags"):
            create_concept(
                vault=vault,
                slug="bad",
                type="concept",
                title="Bad",
                description="Tags is a string.",
                tags="solo-tag",  # type: ignore[arg-type]
                moc="root",
            )

    def test_reserved_root_slug(self, vault: Path) -> None:
        with pytest.raises(ValueError, match="root.*reserved"):
            create_concept(
                vault=vault,
                slug="root",
                type="moc",
                title="Root",
                description="Trying root slug.",
                tags=["root"],
                moc="root",
            )


# ─── create_concept: MOC checks ──────────────────────────────────────────────

class TestCreateConceptMOCChecks:
    def test_missing_moc_rejected(self, vault: Path) -> None:
        with pytest.raises(ValueError, match="nonexistent.*does not exist"):
            create_concept(
                vault=vault,
                slug="test",
                type="concept",
                title="Test",
                description="Missing MOC.",
                tags=["test"],
                moc="nonexistent",
            )

    def test_missing_moc_error_message_says_create_first(self, vault: Path) -> None:
        with pytest.raises(ValueError, match="Create the MOC explicitly first"):
            create_concept(
                vault=vault,
                slug="test",
                type="concept",
                title="Test",
                description="Missing MOC.",
                tags=["test"],
                moc="nonexistent",
            )

    def test_moc_must_be_type_moc(self, vault: Path, ai_moc: str) -> None:
        """Using a concept note as MOC is rejected."""
        create_concept(
            vault=vault,
            slug="not-a-moc",
            type="concept",
            title="Not a MOC",
            description="This is a concept.",
            tags=["test"],
            moc="ai",
            force=True,
        )
        with pytest.raises(ValueError, match="not a MOC"):
            create_concept(
                vault=vault,
                slug="under-concept",
                type="concept",
                title="Under Concept",
                description="Trying to use a concept as MOC.",
                tags=["test"],
                moc="not-a-moc",
            )

    def test_moc_must_exist_for_moc_creation(self, vault: Path) -> None:
        """MOCs themselves need a parent MOC."""
        with pytest.raises(ValueError, match="does not exist"):
            create_concept(
                vault=vault,
                slug="orphan-moc",
                type="moc",
                title="Orphan MOC",
                description="No parent.",
                tags=["moc"],
                moc="nonexistent-parent",
            )


# ─── create_concept: near-dedup ──────────────────────────────────────────────

class TestCreateConceptDedup:
    def test_exact_slug_dedup_rejected(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="machine-learning",
            type="concept",
            title="Machine Learning",
            description="A field.",
            tags=["ai"],
            moc="ai",
        )
        with pytest.raises(ValueError, match="Near-duplicate"):
            create_concept(
                vault=vault,
                slug="machine-learning",
                type="concept",
                title="ML Again",
                description="Duplicate slug.",
                tags=["ai"],
                moc="ai",
            )

    def test_title_dedup_rejected(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="ml-v1",
            type="concept",
            title="Machine Learning",
            description="First version.",
            tags=["ai"],
            moc="ai",
        )
        with pytest.raises(ValueError, match="Near-duplicate"):
            create_concept(
                vault=vault,
                slug="ml-v2",
                type="concept",
                title="Machine Learning",
                description="Same title, different slug.",
                tags=["ai"],
                moc="ai",
            )

    def test_dedup_error_lists_matching_slugs(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="neural-networks",
            type="concept",
            title="Neural Networks",
            description="NN.",
            tags=["ai"],
            moc="ai",
        )
        with pytest.raises(ValueError, match=r"\[.*neural-networks.*\]"):
            create_concept(
                vault=vault,
                slug="neural-networks",
                type="concept",
                title="Neural Networks Again",
                description="Dup.",
                tags=["ai"],
                moc="ai",
            )

    def test_dedup_error_says_enrich_or_force(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="reinforcement-learning",
            type="concept",
            title="Reinforcement Learning",
            description="RL.",
            tags=["ai"],
            moc="ai",
        )
        with pytest.raises(ValueError, match="Enrich.*force=true"):
            create_concept(
                vault=vault,
                slug="reinforcement-learning",
                type="concept",
                title="RL Again",
                description="Dup.",
                tags=["ai"],
                moc="ai",
            )

    def test_force_overrides_dedup_but_not_existing_slug(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="machine-learning",
            type="concept",
            title="Machine Learning",
            description="First.",
            tags=["ai"],
            moc="ai",
        )
        # force=True bypasses dedup similarity but must NOT overwrite existing slug
        with pytest.raises(ValueError, match="already exists"):
            create_concept(
                vault=vault,
                slug="machine-learning",
                type="concept",
                title="ML Again",
                description="Force attempt.",
                tags=["ai"],
                moc="ai",
                force=True,
            )


# ─── create_concept: bidirectional wiring ─────────────────────────────────────

class TestCreateConceptBidirectional:
    def test_note_links_to_moc(self, vault: Path, ai_moc: str) -> None:
        """The new concept has a MOCs section linking to its parent MOC."""
        create_concept(
            vault=vault,
            slug="test-link",
            type="concept",
            title="Test Link",
            description="Bidirectional test.",
            tags=["test"],
            moc="ai",
        )
        content = (vault / "notes" / "test-link.md").read_text()
        _, body = parse_frontmatter(content)
        assert "## MOCs" in body
        assert "[Artificial Intelligence](ai.md)" in body

    def test_moc_links_to_note(self, vault: Path, ai_moc: str) -> None:
        """The MOC's Members section contains a link to the new concept."""
        create_concept(
            vault=vault,
            slug="test-member",
            type="concept",
            title="Test Member",
            description="MOC should link to me.",
            tags=["test"],
            moc="ai",
        )
        moc_content = (vault / "notes" / "ai.md").read_text()
        _, moc_body = parse_frontmatter(moc_content)
        members = parse_member_links(moc_body)
        assert "test-member" in members

    def test_moc_title_used_in_link(self, vault: Path, ai_moc: str) -> None:
        """The link text uses the MOC's title, not its slug."""
        create_concept(
            vault=vault,
            slug="test-title-link",
            type="concept",
            title="Test",
            description="Check link text.",
            tags=["test"],
            moc="ai",
        )
        content = (vault / "notes" / "test-title-link.md").read_text()
        assert "[Artificial Intelligence](ai.md)" in content

    def test_multiple_members_in_moc(self, vault: Path, ai_moc: str) -> None:
        """Multiple concepts can be added to the same MOC."""
        for name in ("concept-a", "concept-b", "concept-c"):
            create_concept(
                vault=vault,
                slug=name,
                type="concept",
                title=name.replace("-", " ").title(),
                description=f"Concept {name}.",
                tags=["test"],
                moc="ai",
            )
        moc_content = (vault / "notes" / "ai.md").read_text()
        _, moc_body = parse_frontmatter(moc_content)
        members = parse_member_links(moc_body)
        assert "concept-a" in members
        assert "concept-b" in members
        assert "concept-c" in members

    def test_moc_under_root(self, vault: Path) -> None:
        """A MOC can be created under root, and root links back."""
        create_concept(
            vault=vault,
            slug="science",
            type="moc",
            title="Science",
            description="Science MOC.",
            tags=["science", "moc"],
            moc="root",
        )
        # Root should link to the new MOC
        root_content = (vault / "notes" / "root.md").read_text()
        _, root_body = parse_frontmatter(root_content)
        assert "science" in parse_member_links(root_body)

    def test_sub_moc_links_to_parent_moc(self, vault: Path, ai_moc: str) -> None:
        """A MOC created under another MOC links to its parent."""
        create_concept(
            vault=vault,
            slug="deep-learning",
            type="moc",
            title="Deep Learning",
            description="DL sub-MOC.",
            tags=["ai", "deep-learning", "moc"],
            moc="ai",
        )
        content = (vault / "notes" / "deep-learning.md").read_text()
        _, body = parse_frontmatter(content)
        assert "[Artificial Intelligence](ai.md)" in body


# ─── create_concept: all supported types ──────────────────────────────────────

class TestCreateConceptTypes:
    @pytest.mark.parametrize("note_type", ["concept", "source", "synthesis"])
    def test_all_types_accepted(self, vault: Path, ai_moc: str, note_type: str) -> None:
        slug = create_concept(
            vault=vault,
            slug=f"test-{note_type}",
            type=note_type,
            title=f"Test {note_type.title()}",
            description=f"A {note_type} note.",
            tags=["test"],
            moc="ai",
        )
        content = (vault / "notes" / f"{slug}.md").read_text()
        fm, _ = parse_frontmatter(content)
        assert fm["type"] == note_type

    def test_moc_type_creates_moc(self, vault: Path) -> None:
        """Creating with type=moc produces a valid MOC note."""
        create_concept(
            vault=vault,
            slug="new-moc",
            type="moc",
            title="New MOC",
            description="A fresh MOC.",
            tags=["moc"],
            moc="root",
        )
        content = (vault / "notes" / "new-moc.md").read_text()
        fm, _ = parse_frontmatter(content)
        assert fm["type"] == "moc"
        assert validate_frontmatter(fm) == []


# ─── Integration: full workflow ──────────────────────────────────────────────

class TestIntegrationWorkflow:
    def test_full_create_workflow(self, vault: Path) -> None:
        """End-to-end: MOC → concept → verify links → verify git."""
        # 1. Create an AI MOC under root
        create_concept(
            vault=vault,
            slug="ai",
            type="moc",
            title="Artificial Intelligence",
            description="MOC for AI concepts.",
            tags=["ai", "moc"],
            moc="root",
        )

        # 2. Create a concept under the AI MOC
        create_concept(
            vault=vault,
            slug="reinforcement-learning",
            type="concept",
            title="Reinforcement Learning",
            description="Learning via reward signals.",
            tags=["ai", "training", "rl"],
            moc="ai",
            body="## Summary\n\nRL is a paradigm.\n",
        )

        # 3. Verify the concept file
        rl_content = (vault / "notes" / "reinforcement-learning.md").read_text()
        rl_fm, rl_body = parse_frontmatter(rl_content)
        assert rl_fm["type"] == "concept"
        assert rl_fm["title"] == "Reinforcement Learning"
        assert validate_frontmatter(rl_fm) == []
        assert "## MOCs" in rl_body
        assert "[Artificial Intelligence](ai.md)" in rl_body
        assert "RL is a paradigm." in rl_body

        # 4. Verify the MOC links back
        ai_content = (vault / "notes" / "ai.md").read_text()
        _, ai_body = parse_frontmatter(ai_content)
        members = parse_member_links(ai_body)
        assert "reinforcement-learning" in members

        # 5. Verify root links to AI MOC
        root_content = (vault / "notes" / "root.md").read_text()
        _, root_body = parse_frontmatter(root_content)
        root_members = parse_member_links(root_body)
        assert "ai" in root_members

        # 6. Verify git log has one commit per mutation
        result = subprocess.run(
            ["git", "log", "--oneline"],
            cwd=vault,
            capture_output=True,
            text=True,
            check=True,
        )
        log_lines = result.stdout.strip().split("\n")
        commit_messages = [line.split(" ", 1)[1] for line in log_lines]
        assert "create: ai" in commit_messages
        assert "create: reinforcement-learning" in commit_messages

    def test_no_file_written_on_validation_error(self, vault: Path) -> None:
        """Failed validation must not leave partial artifacts."""
        with pytest.raises(ValueError):
            create_concept(
                vault=vault,
                slug="should-not-exist",
                type="invalid-type",
                title="Nope",
                description="Will fail.",
                tags=["test"],
                moc="root",
            )
        assert not (vault / "notes" / "should-not-exist.md").exists()

    def test_no_file_written_on_dedup_error(self, vault: Path, ai_moc: str) -> None:
        """Failed dedup must not write the duplicate note."""
        create_concept(
            vault=vault,
            slug="machine-learning",
            type="concept",
            title="Machine Learning",
            description="First.",
            tags=["ai"],
            moc="ai",
        )
        with pytest.raises(ValueError, match="Near-duplicate"):
            create_concept(
                vault=vault,
                slug="machine-learning",
                type="concept",
                title="Machine Learning Again",
                description="Should fail.",
                tags=["ai"],
                moc="ai",
            )
        # Only the original should exist; no duplicate file
        notes = list_notes(vault)
        ml_slugs = [s for s, _ in notes if s == "machine-learning"]
        assert len(ml_slugs) == 1

    def test_moc_unchanged_on_dedup_rejection(self, vault: Path, ai_moc: str) -> None:
        """MOC member list must not be updated when dedup rejects."""
        create_concept(
            vault=vault,
            slug="reinforcement-learning",
            type="concept",
            title="Reinforcement Learning",
            description="RL.",
            tags=["ai"],
            moc="ai",
        )
        # Record MOC state before failed attempt
        moc_before = (vault / "notes" / "ai.md").read_text()

        with pytest.raises(ValueError, match="Near-duplicate"):
            create_concept(
                vault=vault,
                slug="reinforcement-learning",
                type="concept",
                title="RL Duplicate",
                description="Should fail.",
                tags=["ai"],
                moc="ai",
            )

        moc_after = (vault / "notes" / "ai.md").read_text()
        assert moc_before == moc_after


# ─── Concurrent create: race regression ─────────────────────────────────────

class TestConcurrentCreate:
    """Regression test for the MOC write-clobber race (PLAN workstream A).

    Spawns multiple threads that concurrently create concepts under the same
    MOC.  Without the _MUTATION_LOCK, concurrent read-modify-write of the
    MOC file would clobber member links — the last writer wins and earlier
    links are silently dropped.

    With the lock, all member links survive and each create produces exactly
    one git commit.
    """

    def test_concurrent_creates_preserve_all_moc_links(self, vault: Path) -> None:
        """All member links survive concurrent create_concept calls."""
        # Create a MOC to host the concurrent concepts
        create_concept(
            vault=vault,
            slug="concurrent-moc",
            type="moc",
            title="Concurrent MOC",
            description="MOC for concurrency test.",
            tags=["moc", "test"],
            moc="root",
        )

        # Use distinct slugs, titles, and tags to avoid the near-dedup check.
        # The race is on the MOC write, not on dedup.
        concepts = [
            ("alpha", "Alpha Theory", ["alpha"]),
            ("beta-model", "Beta Model", ["beta"]),
            ("gamma-ray", "Gamma Ray Burst", ["gamma"]),
            ("delta-force", "Delta Force Method", ["delta"]),
            ("epsilon", "Epsilon Greedy", ["epsilon"]),
            ("zeta-framework", "Zeta Framework", ["zeta"]),
            ("eta-optimizer", "Eta Optimizer", ["eta"]),
            ("theta-policy", "Theta Policy Gradient", ["theta"]),
        ]
        errors: list[Exception] = []

        def create_one(slug: str, title: str, tags: list[str]) -> None:
            try:
                create_concept(
                    vault=vault,
                    slug=slug,
                    type="concept",
                    title=title,
                    description=f"Description for {slug}.",
                    tags=tags,
                    moc="concurrent-moc",
                )
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=create_one, args=(s, t, tg))
            for s, t, tg in concepts
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # No thread should have errored
        assert errors == [], f"Unexpected errors during concurrent create: {errors}"

        # Every member link must survive in the MOC body
        expected_slugs = [s for s, _, _ in concepts]
        moc_content = (vault / "notes" / "concurrent-moc.md").read_text()
        _, moc_body = parse_frontmatter(moc_content)
        members = parse_member_links(moc_body)
        for slug in expected_slugs:
            assert slug in members, (
                f"'{slug}' missing from MOC members after concurrent create. "
                f"Surviving members: {members}"
            )

    def test_concurrent_creates_one_commit_each(self, vault: Path) -> None:
        """Each concurrent create produces exactly one git commit."""
        create_concept(
            vault=vault,
            slug="commit-moc",
            type="moc",
            title="Commit MOC",
            description="MOC for commit count test.",
            tags=["moc", "test"],
            moc="root",
        )

        # Use distinct slugs to avoid dedup; the race is on MOC write.
        concepts = [
            ("one-alpha", "One Alpha", ["one"]),
            ("two-beta", "Two Beta", ["two"]),
            ("three-gamma", "Three Gamma", ["three"]),
            ("four-delta", "Four Delta", ["four"]),
            ("five-epsilon", "Five Epsilon", ["five"]),
            ("six-zeta", "Six Zeta", ["six"]),
        ]
        slugs = [s for s, _, _ in concepts]
        errors: list[Exception] = []

        def create_one(slug: str, title: str, tags: list[str]) -> None:
            try:
                create_concept(
                    vault=vault,
                    slug=slug,
                    type="concept",
                    title=title,
                    description=f"Description for {slug}.",
                    tags=tags,
                    moc="commit-moc",
                )
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=create_one, args=(s, t, tg))
            for s, t, tg in concepts
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == [], f"Unexpected errors: {errors}"

        # Verify one commit per create
        result = subprocess.run(
            ["git", "log", "--oneline"],
            cwd=vault,
            capture_output=True,
            text=True,
            check=True,
        )
        # Count commits matching "create: <slug>" for our slugs
        commit_lines = [
            line for line in result.stdout.strip().split("\n")
            if any(f"create: {s}" in line for s in slugs)
        ]
        assert len(commit_lines) == len(slugs), (
            f"Expected {len(slugs)} commits for concurrent creates, "
            f"got {len(commit_lines)}: {commit_lines}"
        )

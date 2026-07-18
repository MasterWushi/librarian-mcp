"""Tests for lint_graph — slice 5.

Covers all five finding categories:
  - broken_link: standard Markdown .md link to nonexistent target
  - orphan: concept/synthesis not reachable from root MOC
  - frontmatter: malformed YAML, missing required fields, invalid type
  - wikilink: Obsidian [[...]] syntax detected
  - slug_format: filename not valid lowercase kebab-case ASCII

Plus:
  - clean graph (no findings)
  - nested MOC reachability
  - malformed YAML resilience (file readable, findings returned)
  - proof: worktree and commit count unchanged after lint

Each test uses a fresh tmp vault to avoid cross-test leakage.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from librarian.linkgraph import (
    CATEGORY_BROKEN_LINK,
    CATEGORY_FRONTMATTER,
    CATEGORY_ORPHAN,
    CATEGORY_SLUG_FORMAT,
    CATEGORY_WIKILINK,
    Finding,
    lint_graph,
)
from librarian.vault import (
    create_concept,
    init_vault,
    serialize_frontmatter,
    utc_now_iso,
)


# ─── Helpers ─────────────────────────────────────────────────────────────────

def findings_of(findings: list[Finding], category: str) -> list[Finding]:
    """Filter findings by category."""
    return [f for f in findings if f.category == category]


def finding_slugs(findings: list[Finding], category: str) -> set[str]:
    """Return set of slugs with findings in the given category."""
    return {f.slug for f in findings if f.category == category}


def has_finding(findings: list[Finding], category: str, slug: str) -> bool:
    """Check if any finding matches (category, slug)."""
    return any(f.category == category and f.slug == slug for f in findings)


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


# ─── Broken links ────────────────────────────────────────────────────────────

class TestBrokenLinks:
    def test_broken_link_to_nonexistent_note(self, vault: Path, ai_moc: str) -> None:
        """A standard Markdown link to a nonexistent .md target is flagged."""
        create_concept(
            vault=vault,
            slug="ml",
            type="concept",
            title="Machine Learning",
            description="ML concept.",
            tags=["ai"],
            moc="ai",
            body="## Summary\n\nSee also [Missing](nonexistent.md).\n",
        )
        findings = lint_graph(vault)
        broken = findings_of(findings, CATEGORY_BROKEN_LINK)
        assert any(
            f.slug == "ml" and "nonexistent" in f.message for f in broken
        )

    def test_valid_link_not_flagged(self, vault: Path, ai_moc: str) -> None:
        """A link to an existing note is not flagged as broken."""
        create_concept(
            vault=vault,
            slug="rl",
            type="concept",
            title="Reinforcement Learning",
            description="RL.",
            tags=["ai"],
            moc="ai",
        )
        create_concept(
            vault=vault,
            slug="ml",
            type="concept",
            title="Machine Learning",
            description="ML.",
            tags=["ai"],
            moc="ai",
            body="## Summary\n\nRelated: [RL](rl.md).\n",
        )
        findings = lint_graph(vault)
        broken = findings_of(findings, CATEGORY_BROKEN_LINK)
        ml_broken = [f for f in broken if f.slug == "ml"]
        assert ml_broken == []

    def test_multiple_broken_links(self, vault: Path, ai_moc: str) -> None:
        """Multiple broken links in the same note produce separate findings."""
        create_concept(
            vault=vault,
            slug="test",
            type="concept",
            title="Test",
            description="Test.",
            tags=["test"],
            moc="ai",
            body="## Summary\n\n[A](alpha.md) and [B](beta.md).\n",
        )
        findings = lint_graph(vault)
        broken = findings_of(findings, CATEGORY_BROKEN_LINK)
        targets = [f.message for f in broken if f.slug == "test"]
        assert len(targets) == 2

    def test_broken_link_severity_is_error(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="test",
            type="concept",
            title="Test",
            description="Test.",
            tags=["test"],
            moc="ai",
            body="See [X](x.md).\n",
        )
        findings = lint_graph(vault)
        broken = findings_of(findings, CATEGORY_BROKEN_LINK)
        assert all(f.severity == "error" for f in broken)


# ─── Orphan concepts ─────────────────────────────────────────────────────────

class TestOrphanConcepts:
    def test_orphan_concept_detected(self, vault: Path, ai_moc: str) -> None:
        """A concept not reachable from root MOC via membership graph is orphan."""
        create_concept(
            vault=vault,
            slug="orphan",
            type="concept",
            title="Orphan",
            description="Not in any MOC's member list.",
            tags=["test"],
            moc="ai",
        )
        # Remove the concept from the MOC's member list to make it an orphan
        ai_path = vault / "notes" / "ai.md"
        content = ai_path.read_text()
        content = content.replace("- [Orphan](orphan.md)\n", "")
        ai_path.write_text(content)

        findings = lint_graph(vault)
        orphans = findings_of(findings, CATEGORY_ORPHAN)
        assert "orphan" in {f.slug for f in orphans}

    def test_reachable_concept_not_orphan(self, vault: Path, ai_moc: str) -> None:
        """A concept in a MOC's member list is not an orphan."""
        create_concept(
            vault=vault,
            slug="ml",
            type="concept",
            title="Machine Learning",
            description="ML.",
            tags=["ai"],
            moc="ai",
        )
        findings = lint_graph(vault)
        orphans = findings_of(findings, CATEGORY_ORPHAN)
        assert "ml" not in {f.slug for f in orphans}

    def test_root_moc_exemption(self, vault: Path) -> None:
        """Root MOC is not flagged as orphan even though no MOC lists it."""
        findings = lint_graph(vault)
        orphans = findings_of(findings, CATEGORY_ORPHAN)
        assert "root" not in {f.slug for f in orphans}

    def test_nested_moc_reachability(self, vault: Path, ai_moc: str) -> None:
        """Concept under a nested MOC chain is reachable: root -> ai -> deep -> concept."""
        create_concept(
            vault=vault,
            slug="deep-moc",
            type="moc",
            title="Deep Learning",
            description="Sub-MOC.",
            tags=["ai", "moc"],
            moc="ai",
        )
        create_concept(
            vault=vault,
            slug="deep-concept",
            type="concept",
            title="Deep Concept",
            description="Nested concept.",
            tags=["ai"],
            moc="deep-moc",
        )
        findings = lint_graph(vault)
        orphans = findings_of(findings, CATEGORY_ORPHAN)
        assert "deep-concept" not in {f.slug for f in orphans}

    def test_orphan_synthesis_detected(self, vault: Path, ai_moc: str) -> None:
        """A synthesis note not reachable from root is orphan."""
        create_concept(
            vault=vault,
            slug="my-synthesis",
            type="synthesis",
            title="My Synthesis",
            description="A synthesis.",
            tags=["test"],
            moc="ai",
        )
        # Remove from MOC's member list
        ai_path = vault / "notes" / "ai.md"
        content = ai_path.read_text()
        content = content.replace("- [My Synthesis](my-synthesis.md)\n", "")
        ai_path.write_text(content)

        findings = lint_graph(vault)
        orphans = findings_of(findings, CATEGORY_ORPHAN)
        assert "my-synthesis" in {f.slug for f in orphans}

    def test_orphan_severity_is_error(self, vault: Path, ai_moc: str) -> None:
        create_concept(
            vault=vault,
            slug="orphan",
            type="concept",
            title="Orphan",
            description="Orphan.",
            tags=["test"],
            moc="ai",
        )
        # Remove from MOC
        ai_path = vault / "notes" / "ai.md"
        content = ai_path.read_text()
        content = content.replace("- [Orphan](orphan.md)\n", "")
        ai_path.write_text(content)

        findings = lint_graph(vault)
        orphans = findings_of(findings, CATEGORY_ORPHAN)
        assert all(f.severity == "error" for f in orphans)

    def test_disconnected_moc_not_orphan(self, vault: Path, ai_moc: str) -> None:
        """A MOC not reachable from root is NOT flagged as orphan (only concepts/syntheses)."""
        # Create a MOC under root
        create_concept(
            vault=vault,
            slug="physics",
            type="moc",
            title="Physics",
            description="Physics MOC.",
            tags=["physics", "moc"],
            moc="root",
        )
        # Remove it from root's member list to disconnect it
        root_path = vault / "notes" / "root.md"
        content = root_path.read_text()
        content = content.replace("- [Physics](physics.md)\n", "")
        root_path.write_text(content)

        findings = lint_graph(vault)
        orphans = findings_of(findings, CATEGORY_ORPHAN)
        # MOCs are structural — they are not orphan candidates
        assert "physics" not in {f.slug for f in orphans}

    def test_source_notes_not_orphan_candidates(self, vault: Path, ai_moc: str) -> None:
        """Source notes are not checked for orphan status."""
        create_concept(
            vault=vault,
            slug="my-source",
            type="source",
            title="My Source",
            description="Source material.",
            tags=["test"],
            moc="ai",
        )
        # Remove from MOC
        ai_path = vault / "notes" / "ai.md"
        content = ai_path.read_text()
        content = content.replace("- [My Source](my-source.md)\n", "")
        ai_path.write_text(content)

        findings = lint_graph(vault)
        orphans = findings_of(findings, CATEGORY_ORPHAN)
        assert "my-source" not in {f.slug for f in orphans}


# ─── Frontmatter: malformed YAML ─────────────────────────────────────────────

class TestFrontmatterMalformedYAML:
    def test_malformed_yaml_detected(self, vault: Path) -> None:
        """A file with unparseable YAML frontmatter is flagged."""
        bad_path = vault / "notes" / "bad-yaml.md"
        bad_path.write_text(
            "---\ntype: concept\ntitle: [unclosed bracket\n---\nBody.\n",
            encoding="utf-8",
        )
        findings = lint_graph(vault)
        fm_findings = findings_of(findings, CATEGORY_FRONTMATTER)
        assert any(
            f.slug == "bad-yaml" and "malformed" in f.message.lower()
            for f in fm_findings
        )

    def test_missing_frontmatter_delimiter(self, vault: Path) -> None:
        """A file with no closing --- is treated as having no frontmatter."""
        bad_path = vault / "notes" / "no-close.md"
        bad_path.write_text(
            "---\ntype: concept\nno closing delimiter\nBody.\n",
            encoding="utf-8",
        )
        findings = lint_graph(vault)
        # No closing --- means parse_frontmatter returns ({}, text, None)
        # So no malformed-YAML error, but missing required fields
        fm_findings = findings_of(findings, CATEGORY_FRONTMATTER)
        slugs_with_fm = {f.slug for f in fm_findings}
        assert "no-close" in slugs_with_fm

    def test_frontmatter_not_a_mapping(self, vault: Path) -> None:
        """Frontmatter that parses to a non-dict is flagged."""
        bad_path = vault / "notes" / "scalar-fm.md"
        bad_path.write_text(
            "---\njust a string\n---\nBody.\n",
            encoding="utf-8",
        )
        findings = lint_graph(vault)
        fm_findings = findings_of(findings, CATEGORY_FRONTMATTER)
        assert any(
            f.slug == "scalar-fm" and "not a mapping" in f.message
            for f in fm_findings
        )

    def test_malformed_yaml_does_not_crash(self, vault: Path) -> None:
        """lint_graph returns findings without raising even on badly broken files."""
        # Write several broken files
        for i in range(3):
            p = vault / "notes" / f"broken-{i}.md"
            p.write_text(f"---\nbroken: [yaml: {{invalid\n---\nBody {i}.\n", encoding="utf-8")
        # Should not raise
        findings = lint_graph(vault)
        assert isinstance(findings, list)


# ─── Frontmatter: missing required fields ────────────────────────────────────

class TestFrontmatterMissingFields:
    def test_missing_type(self, vault: Path) -> None:
        """A note without 'type' field is flagged."""
        bad_path = vault / "notes" / "no-type.md"
        fm = {"title": "No Type", "description": "Missing type.", "tags": ["test"],
              "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        fm_findings = findings_of(findings, CATEGORY_FRONTMATTER)
        assert any(f.slug == "no-type" and "type" in f.message for f in fm_findings)

    def test_missing_title(self, vault: Path) -> None:
        bad_path = vault / "notes" / "no-title.md"
        fm = {"type": "concept", "description": "No title.", "tags": ["test"],
              "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        fm_findings = findings_of(findings, CATEGORY_FRONTMATTER)
        assert any(f.slug == "no-title" and "title" in f.message for f in fm_findings)

    def test_missing_description(self, vault: Path) -> None:
        bad_path = vault / "notes" / "no-desc.md"
        fm = {"type": "concept", "title": "No Desc", "tags": ["test"],
              "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        fm_findings = findings_of(findings, CATEGORY_FRONTMATTER)
        assert any(f.slug == "no-desc" and "description" in f.message for f in fm_findings)

    def test_missing_tags(self, vault: Path) -> None:
        bad_path = vault / "notes" / "no-tags.md"
        fm = {"type": "concept", "title": "No Tags", "description": "Missing tags.",
              "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        fm_findings = findings_of(findings, CATEGORY_FRONTMATTER)
        assert any(f.slug == "no-tags" and "tags" in f.message for f in fm_findings)

    def test_missing_created(self, vault: Path) -> None:
        bad_path = vault / "notes" / "no-created.md"
        fm = {"type": "concept", "title": "No Created", "description": "Missing.",
              "tags": ["test"], "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        fm_findings = findings_of(findings, CATEGORY_FRONTMATTER)
        assert any(f.slug == "no-created" and "created" in f.message for f in fm_findings)

    def test_missing_updated(self, vault: Path) -> None:
        bad_path = vault / "notes" / "no-updated.md"
        fm = {"type": "concept", "title": "No Updated", "description": "Missing.",
              "tags": ["test"], "created": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        fm_findings = findings_of(findings, CATEGORY_FRONTMATTER)
        assert any(f.slug == "no-updated" and "updated" in f.message for f in fm_findings)

    def test_invalid_type_value(self, vault: Path) -> None:
        """A note with type not in VALID_TYPES is flagged."""
        bad_path = vault / "notes" / "bad-type.md"
        fm = {"type": "article", "title": "Bad Type", "description": "Invalid.",
              "tags": ["test"], "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        fm_findings = findings_of(findings, CATEGORY_FRONTMATTER)
        assert any(
            f.slug == "bad-type" and "invalid type" in f.message.lower()
            for f in fm_findings
        )

    def test_multiple_missing_fields(self, vault: Path) -> None:
        """A note missing several fields produces one finding per field."""
        bad_path = vault / "notes" / "sparse.md"
        fm = {"type": "concept"}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        fm_findings = [f for f in findings if f.category == CATEGORY_FRONTMATTER and f.slug == "sparse"]
        missing_fields = {f.message.split(": ")[1] for f in fm_findings}
        assert "title" in missing_fields
        assert "description" in missing_fields
        assert "tags" in missing_fields
        assert "created" in missing_fields
        assert "updated" in missing_fields

    def test_frontmatter_severity_is_error(self, vault: Path) -> None:
        bad_path = vault / "notes" / "no-fm.md"
        bad_path.write_text("No frontmatter at all.\n", encoding="utf-8")
        findings = lint_graph(vault)
        fm_findings = findings_of(findings, CATEGORY_FRONTMATTER)
        assert all(f.severity == "error" for f in fm_findings)


# ─── WikiLink syntax ─────────────────────────────────────────────────────────

class TestWikiLinkSyntax:
    def test_wikilink_detected(self, vault: Path, ai_moc: str) -> None:
        """WikiLink [[...]] syntax is flagged."""
        create_concept(
            vault=vault,
            slug="test-wiki",
            type="concept",
            title="Test Wiki",
            description="Has wikilinks.",
            tags=["test"],
            moc="ai",
            body="## Summary\n\nSee [[machine-learning]] for details.\n",
        )
        findings = lint_graph(vault)
        wiki_findings = findings_of(findings, CATEGORY_WIKILINK)
        assert "test-wiki" in {f.slug for f in wiki_findings}

    def test_wikilink_in_frontmatter_detected(self, vault: Path) -> None:
        """WikiLink in frontmatter (e.g. description) is also flagged."""
        bad_path = vault / "notes" / "wiki-fm.md"
        fm = {"type": "concept", "title": "Wiki FM", "description": "See [[other]].",
              "tags": ["test"], "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        wiki_findings = findings_of(findings, CATEGORY_WIKILINK)
        assert "wiki-fm" in {f.slug for f in wiki_findings}

    def test_no_wikilink_not_flagged(self, vault: Path, ai_moc: str) -> None:
        """Standard Markdown links do not trigger WikiLink findings."""
        create_concept(
            vault=vault,
            slug="test-clean",
            type="concept",
            title="Clean",
            description="No wikilinks.",
            tags=["test"],
            moc="ai",
            body="See [ML](machine-learning.md).\n",
        )
        findings = lint_graph(vault)
        wiki_findings = findings_of(findings, CATEGORY_WIKILINK)
        assert "test-clean" not in {f.slug for f in wiki_findings}

    def test_wikilink_severity_is_warning(self, vault: Path, ai_moc: str) -> None:
        """WikiLinks are warnings (not errors) since they don't break the graph."""
        create_concept(
            vault=vault,
            slug="wiki-warn",
            type="concept",
            title="Wiki Warn",
            description="Has wikilink.",
            tags=["test"],
            moc="ai",
            body="See [[something]].\n",
        )
        findings = lint_graph(vault)
        wiki_findings = findings_of(findings, CATEGORY_WIKILINK)
        assert all(f.severity == "warning" for f in wiki_findings)

    def test_multiple_wikilinks_single_finding(self, vault: Path, ai_moc: str) -> None:
        """Multiple WikiLinks in one note produce one finding (not per-link)."""
        create_concept(
            vault=vault,
            slug="multi-wiki",
            type="concept",
            title="Multi Wiki",
            description="Multiple wikilinks.",
            tags=["test"],
            moc="ai",
            body="See [[a]] and [[b]] and [[c]].\n",
        )
        findings = lint_graph(vault)
        wiki_findings = [f for f in findings if f.category == CATEGORY_WIKILINK and f.slug == "multi-wiki"]
        assert len(wiki_findings) == 1


# ─── Slug-format violations ──────────────────────────────────────────────────

class TestSlugFormat:
    def test_uppercase_slug_flagged(self, vault: Path) -> None:
        """A slug with uppercase letters is flagged."""
        bad_path = vault / "notes" / "BadSlug.md"
        fm = {"type": "concept", "title": "Bad", "description": "Upper.",
              "tags": ["test"], "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        slug_findings = findings_of(findings, CATEGORY_SLUG_FORMAT)
        assert "BadSlug" in {f.slug for f in slug_findings}

    def test_underscore_slug_flagged(self, vault: Path) -> None:
        """A slug with underscores is flagged (should be hyphens)."""
        bad_path = vault / "notes" / "my_concept.md"
        fm = {"type": "concept", "title": "Bad", "description": "Underscore.",
              "tags": ["test"], "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        slug_findings = findings_of(findings, CATEGORY_SLUG_FORMAT)
        assert "my_concept" in {f.slug for f in slug_findings}

    def test_spaces_in_slug_flagged(self, vault: Path) -> None:
        """A slug with spaces is flagged."""
        bad_path = vault / "notes" / "my concept.md"
        fm = {"type": "concept", "title": "Bad", "description": "Spaces.",
              "tags": ["test"], "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        slug_findings = findings_of(findings, CATEGORY_SLUG_FORMAT)
        assert "my concept" in {f.slug for f in slug_findings}

    def test_special_chars_slug_flagged(self, vault: Path) -> None:
        """A slug with special characters is flagged."""
        bad_path = vault / "notes" / "C++templates.md"
        fm = {"type": "concept", "title": "Bad", "description": "Special.",
              "tags": ["test"], "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        slug_findings = findings_of(findings, CATEGORY_SLUG_FORMAT)
        assert "C++templates" in {f.slug for f in slug_findings}

    def test_trailing_hyphen_slug_flagged(self, vault: Path) -> None:
        """A slug with trailing hyphen is flagged."""
        bad_path = vault / "notes" / "concept-.md"
        fm = {"type": "concept", "title": "Bad", "description": "Trailing.",
              "tags": ["test"], "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        slug_findings = findings_of(findings, CATEGORY_SLUG_FORMAT)
        assert "concept-" in {f.slug for f in slug_findings}

    def test_consecutive_hyphens_slug_flagged(self, vault: Path) -> None:
        """A slug with consecutive hyphens is flagged."""
        bad_path = vault / "notes" / "my--concept.md"
        fm = {"type": "concept", "title": "Bad", "description": "Double hyphen.",
              "tags": ["test"], "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path.write_text(serialize_frontmatter(fm, "Body.\n"), encoding="utf-8")
        findings = lint_graph(vault)
        slug_findings = findings_of(findings, CATEGORY_SLUG_FORMAT)
        assert "my--concept" in {f.slug for f in slug_findings}

    def test_valid_slug_not_flagged(self, vault: Path, ai_moc: str) -> None:
        """A valid lowercase kebab-case slug is not flagged."""
        create_concept(
            vault=vault,
            slug="my-valid-concept",
            type="concept",
            title="Valid",
            description="Good slug.",
            tags=["test"],
            moc="ai",
        )
        findings = lint_graph(vault)
        slug_findings = findings_of(findings, CATEGORY_SLUG_FORMAT)
        assert "my-valid-concept" not in {f.slug for f in slug_findings}

    def test_slug_format_severity_is_error(self, vault: Path) -> None:
        bad_path = vault / "notes" / "BadSlug.md"
        bad_path.write_text("No frontmatter.\n", encoding="utf-8")
        findings = lint_graph(vault)
        slug_findings = findings_of(findings, CATEGORY_SLUG_FORMAT)
        assert all(f.severity == "error" for f in slug_findings)


# ─── Clean graph ──────────────────────────────────────────────────────────────

class TestCleanGraph:
    def test_clean_vault_no_findings(self, vault: Path, ai_moc: str) -> None:
        """A well-formed vault with proper MOC structure produces no findings."""
        create_concept(
            vault=vault,
            slug="machine-learning",
            type="concept",
            title="Machine Learning",
            description="A field of AI.",
            tags=["ai", "ml"],
            moc="ai",
            body="## Summary\n\nML is a subset of AI.\n",
        )
        findings = lint_graph(vault)
        assert findings == []

    def test_empty_vault_clean(self, vault: Path) -> None:
        """A vault with only root MOC produces no findings."""
        findings = lint_graph(vault)
        assert findings == []

    def test_multiple_mocs_clean(self, vault: Path) -> None:
        """Multiple MOCs with properly wired concepts produce no findings."""
        create_concept(
            vault=vault,
            slug="ai",
            type="moc",
            title="AI",
            description="AI MOC.",
            tags=["ai", "moc"],
            moc="root",
        )
        create_concept(
            vault=vault,
            slug="science",
            type="moc",
            title="Science",
            description="Science MOC.",
            tags=["science", "moc"],
            moc="root",
        )
        create_concept(
            vault=vault,
            slug="ml",
            type="concept",
            title="ML",
            description="Machine learning.",
            tags=["ai"],
            moc="ai",
        )
        create_concept(
            vault=vault,
            slug="physics",
            type="concept",
            title="Physics",
            description="Physics concept.",
            tags=["science"],
            moc="science",
        )
        findings = lint_graph(vault)
        assert findings == []


# ─── Determinism ──────────────────────────────────────────────────────────────

class TestDeterminism:
    def test_findings_deterministic_across_calls(self, vault: Path) -> None:
        """Running lint_graph twice produces identical results."""
        bad_path = vault / "notes" / "BadSlug.md"
        bad_path.write_text("No frontmatter.\n", encoding="utf-8")
        bad_path2 = vault / "notes" / "broken.md"
        fm = {"type": "concept", "title": "Broken", "description": "Broken link.",
              "tags": ["test"], "created": utc_now_iso(), "updated": utc_now_iso()}
        bad_path2.write_text(
            serialize_frontmatter(fm, "See [X](nonexistent.md).\n"),
            encoding="utf-8",
        )
        result1 = lint_graph(vault)
        result2 = lint_graph(vault)
        assert result1 == result2

    def test_findings_sorted(self, vault: Path) -> None:
        """Findings are sorted by (category, slug, message)."""
        # Create several files with different issues
        (vault / "notes" / "ZSlug.md").write_text("No fm.\n", encoding="utf-8")
        (vault / "notes" / "ASlug.md").write_text("No fm.\n", encoding="utf-8")
        findings = lint_graph(vault)
        keys = [(f.category, f.slug, f.message) for f in findings]
        assert keys == sorted(keys)

    def test_finding_dataclass_frozen(self) -> None:
        """Finding is immutable (frozen dataclass)."""
        f = Finding(category="test", severity="error", slug="s", message="m")
        with pytest.raises(AttributeError):
            f.slug = "other"  # type: ignore[misc]


# ─── Worktree / commit count unchanged ───────────────────────────────────────

class TestNoMutation:
    def test_worktree_unchanged(self, vault: Path, ai_moc: str) -> None:
        """lint_graph does not modify any files in the vault."""
        create_concept(
            vault=vault,
            slug="ml",
            type="concept",
            title="ML",
            description="ML.",
            tags=["ai"],
            moc="ai",
            body="See [[wikilink]] and [broken](nonexistent.md).\n",
        )
        # Snapshot all files
        notes_dir = vault / "notes"
        before = {
            p.name: p.read_text()
            for p in notes_dir.glob("*.md")
        }
        git_dir = vault / ".git"
        git_before = {
            p.name: p.read_text()
            for p in vault.rglob("*")
            if p.is_file() and ".git" not in p.parts
        }

        lint_graph(vault)

        # Verify no files changed
        after = {
            p.name: p.read_text()
            for p in notes_dir.glob("*.md")
        }
        assert before == after

    def test_commit_count_unchanged(self, vault: Path, ai_moc: str) -> None:
        """lint_graph does not create any git commits."""
        create_concept(
            vault=vault,
            slug="ml",
            type="concept",
            title="ML",
            description="ML.",
            tags=["ai"],
            moc="ai",
        )
        result_before = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        count_before = int(result_before.stdout.strip())

        lint_graph(vault)

        result_after = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        count_after = int(result_after.stdout.strip())
        assert count_after == count_before

    def test_git_status_clean(self, vault: Path, ai_moc: str) -> None:
        """git status shows no changes after lint_graph."""
        create_concept(
            vault=vault,
            slug="ml",
            type="concept",
            title="ML",
            description="ML.",
            tags=["ai"],
            moc="ai",
        )
        # Ensure clean state
        subprocess.run(["git", "add", "-A"], cwd=vault, check=True)
        subprocess.run(["git", "commit", "-m", "clean", "--allow-empty"], cwd=vault, check=True)

        lint_graph(vault)

        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=vault, capture_output=True, text=True, check=True,
        )
        assert result.stdout.strip() == ""


# ─── Structured output serialization ─────────────────────────────────────────

class TestStructuredOutput:
    def test_findings_are_dataclass_instances(self, vault: Path) -> None:
        """All returned findings are Finding dataclass instances."""
        (vault / "notes" / "bad.md").write_text("No fm.\n", encoding="utf-8")
        findings = lint_graph(vault)
        assert len(findings) > 0
        for f in findings:
            assert isinstance(f, Finding)
            assert hasattr(f, "category")
            assert hasattr(f, "severity")
            assert hasattr(f, "slug")
            assert hasattr(f, "message")

    def test_finding_category_is_known(self, vault: Path) -> None:
        """Every finding category is one of the five defined constants."""
        (vault / "notes" / "bad.md").write_text("No fm.\n", encoding="utf-8")
        findings = lint_graph(vault)
        valid_categories = {
            CATEGORY_BROKEN_LINK, CATEGORY_ORPHAN, CATEGORY_FRONTMATTER,
            CATEGORY_WIKILINK, CATEGORY_SLUG_FORMAT,
        }
        for f in findings:
            assert f.category in valid_categories

    def test_finding_severity_is_known(self, vault: Path) -> None:
        """Every finding severity is 'error' or 'warning'."""
        (vault / "notes" / "bad.md").write_text("No fm.\n", encoding="utf-8")
        findings = lint_graph(vault)
        for f in findings:
            assert f.severity in ("error", "warning")


# ─── Edge cases ──────────────────────────────────────────────────────────────

class TestEdgeCases:
    def test_empty_notes_dir(self, tmp_path: Path) -> None:
        """A vault with an empty notes dir produces no findings."""
        v = tmp_path / "vault"
        v.mkdir()
        (v / "notes").mkdir()
        findings = lint_graph(v)
        assert findings == []

    def test_no_notes_dir(self, tmp_path: Path) -> None:
        """A vault without a notes dir produces no findings."""
        v = tmp_path / "vault"
        v.mkdir()
        findings = lint_graph(v)
        assert findings == []

    def test_mixed_valid_and_invalid(self, vault: Path, ai_moc: str) -> None:
        """Mix of valid and invalid notes produces findings only for invalid."""
        create_concept(
            vault=vault,
            slug="valid-concept",
            type="concept",
            title="Valid",
            description="Good.",
            tags=["test"],
            moc="ai",
        )
        (vault / "notes" / "invalid.md").write_text("No frontmatter.\n", encoding="utf-8")
        findings = lint_graph(vault)
        # 'valid-concept' should not appear in any finding
        all_slugs = {f.slug for f in findings}
        assert "valid-concept" not in all_slugs
        assert "invalid" in all_slugs

    def test_root_moc_alone_clean(self, vault: Path) -> None:
        """Root MOC by itself produces no findings (no broken links, not orphan)."""
        findings = lint_graph(vault)
        assert findings == []

    def test_nonexistent_vault(self, tmp_path: Path) -> None:
        """lint_graph on a nonexistent path returns empty list."""
        findings = lint_graph(tmp_path / "nonexistent")
        assert findings == []

"""Regression tests for SKILL.md contracts.

Parses the two skill files and asserts durable behavioral requirements
are present. Uses stdlib + yaml (already a project dependency) for
frontmatter parsing. No brittle exact paragraph matching.
"""

from __future__ import annotations

from pathlib import Path

import yaml
import pytest

# ─── Paths ───────────────────────────────────────────────────────────────────

REPO_ROOT = Path(__file__).resolve().parent.parent
INGEST_SKILL = REPO_ROOT / "skills" / "ingest-github-repo" / "SKILL.md"
HEALTH_SKILL = REPO_ROOT / "skills" / "vault-health-check" / "SKILL.md"


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _read_skill(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _parse_frontmatter(text: str) -> dict:
    """Extract YAML frontmatter from a SKILL.md file."""
    if not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    return yaml.safe_load(parts[1]) or {}


def _body(text: str) -> str:
    """Return everything after the closing --- of frontmatter."""
    if not text.startswith("---"):
        return text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return text
    return parts[2]


def _contains_any(text: str, *substrings: str) -> bool:
    lower = text.lower()
    return any(s.lower() in lower for s in substrings)


def _contains_all(text: str, *substrings: str) -> bool:
    lower = text.lower()
    return all(s.lower() in lower for s in substrings)


# ─── Ingestion skill frontmatter ────────────────────────────────────────────

class TestIngestFrontmatter:
    """Contract: skill file has valid required frontmatter."""

    @pytest.fixture(autouse=True)
    def _load(self):
        self.text = _read_skill(INGEST_SKILL)
        self.fm = _parse_frontmatter(self.text)

    def test_has_name(self):
        assert "name" in self.fm, "Ingestion skill must declare name in frontmatter"
        assert isinstance(self.fm["name"], str)
        assert len(self.fm["name"]) > 0

    def test_has_description(self):
        assert "description" in self.fm, "Ingestion skill must declare description"
        assert isinstance(self.fm["description"], str)
        assert len(self.fm["description"]) > 0


# ─── Ingestion skill behavioral contracts ────────────────────────────────────

class TestIngestContracts:
    """Contract: procedural requirements in the ingestion skill body."""

    @pytest.fixture(autouse=True)
    def _load(self):
        self.body = _body(_read_skill(INGEST_SKILL))

    def test_tool_prerequisites(self):
        """Must distinguish host fetching from the complete Librarian tool set."""
        assert _contains_all(self.body, "lint_graph", "not a librarian mcp tool")
        assert _contains_any(self.body, "fetch_content", "equivalent repository/web-fetch")

    def test_coverage_inventory(self):
        """Must instruct agent to build a coverage inventory before writing."""
        assert _contains_any(self.body, "coverage inventory"), (
            "Ingestion skill must require a coverage inventory"
        )

    def test_complete_snapshot_vs_selected_excerpts(self):
        """Source note must distinguish complete snapshots from excerpts."""
        assert _contains_all(
            self.body, "complete snapshot", "selected excerpts"
        ), "Ingestion skill must define both snapshot labels"

    def test_lifecycle_coverage(self):
        """Must check lifecycle stages for process/workflow repos."""
        assert _contains_any(self.body, "lifecycle coverage", "lifecycle hole"), (
            "Ingestion skill must require lifecycle coverage or hole check"
        )
        # Should enumerate all lifecycle stages
        assert _contains_all(
            self.body, "discovery", "specification", "decomposition",
            "implementation", "review"
        ), "Ingestion skill must reference all lifecycle stages"

    def test_source_gap_behavior(self):
        """Unfetched sources must be flagged as gaps, not asserted as fact."""
        assert _contains_any(self.body, "source gap"), (
            "Ingestion skill must define source-gap behavior"
        )

    def test_query_before_create(self):
        """Agent must call query_knowledge before create_concept for dedup."""
        assert _contains_any(
            self.body, "query before", "query_knowledge", "dedup"
        ), "Ingestion skill must require query-before-create"
        # Source notes must be explicitly included in dedup scope
        assert _contains_any(
            self.body, "including `type: source`", "including type: source"
        ), "Ingestion skill must explicitly include source notes in query-before-create"

    def test_read_before_related_link(self):
        """Agent must read_concept to verify relevance before linking."""
        assert _contains_any(self.body, "read_concept"), (
            "Ingestion skill must require read_concept before linking"
        )
        # Must verify actual relevance, not just keyword overlap
        assert _contains_any(
            self.body, "actual relevance", "verify"
        ), "Ingestion skill must require verifying actual relevance before linking"

    def test_directional_links(self):
        """Related links must be directional with explanations, not bare lists."""
        assert _contains_all(
            self.body, "directional", "explaining"
        ), "Ingestion skill must require both directional links and explanations"

    def test_no_all_to_all(self):
        """Must forbid dense all-to-all cross-linking."""
        assert _contains_any(self.body, "all-to-all"), (
            "Ingestion skill must explicitly forbid all-to-all linking"
        )

    def test_create_examples_include_required_fields(self):
        """Example concept creates must include all agent-supplied required fields."""
        example = self.body.split("## Example flow", 1)[1]
        concept_calls = example.split('type="concept"')[1:]
        assert concept_calls, "Example flow must include a concept create"
        for call in concept_calls:
            call = call.split(")", 1)[0]
            assert _contains_all(call, "title=", "description=", "tags=", "moc=")


# ─── Health check skill frontmatter ─────────────────────────────────────────

class TestHealthFrontmatter:
    """Contract: skill file has valid required frontmatter."""

    @pytest.fixture(autouse=True)
    def _load(self):
        self.text = _read_skill(HEALTH_SKILL)
        self.fm = _parse_frontmatter(self.text)

    def test_has_name(self):
        assert "name" in self.fm, "Health skill must declare name"
        assert isinstance(self.fm["name"], str)
        assert len(self.fm["name"]) > 0

    def test_has_description(self):
        assert "description" in self.fm, "Health skill must declare description"
        assert isinstance(self.fm["description"], str)
        assert len(self.fm["description"]) > 0


# ─── Health check skill behavioral contracts ─────────────────────────────────

class TestHealthContracts:
    """Contract: procedural requirements in the health check skill body."""

    @pytest.fixture(autouse=True)
    def _load(self):
        self.body = _body(_read_skill(HEALTH_SKILL))

    def test_read_only_no_mutation(self):
        """Read-only mode must not call mutating tools."""
        assert _contains_any(self.body, "read-only"), (
            "Health skill must define read-only mode"
        )
        # Must explicitly name the tools that are forbidden
        assert _contains_all(
            self.body, "create_concept", "enrich_concept"
        ), "Health skill must name forbidden mutating tools in read-only mode"
        # Must say "do not call" or equivalent
        assert _contains_any(
            self.body, "do not call", "do **not** call", "do not call any mutating"
        ), "Health skill must explicitly forbid mutating calls in read-only mode"

    def test_wikilinks_manual_repair(self):
        """WikiLinks must be surfaced as manual repairs, not auto-fixed."""
        assert _contains_any(self.body, "wikilink", "wiki link", "[[", "manual"), (
            "Health skill must address WikiLinks"
        )
        assert _contains_any(
            self.body, "manual repair", "manual", "surface"
        ), "Health skill must require WikiLinks as manual repairs"
        # Must explain why: enrich_concept is append-only
        assert _contains_any(
            self.body, "append-only", "append only", "cannot replace"
        ), "Health skill must explain append-only limitation for WikiLinks"

    def test_stale_confidence_and_evidence(self):
        """Stale claims must include confidence level and evidence."""
        assert _contains_all(self.body, "confidence", "evidence"), (
            "Health skill must require confidence and evidence for staleness"
        )
        # Must distinguish conceptual from implementation
        assert _contains_any(
            self.body, "conceptual", "implementation", "directionally"
        ), "Health skill must distinguish conceptual vs implementation staleness"

    def test_lifecycle_holes(self):
        """Must detect lifecycle holes in knowledge chains."""
        assert _contains_any(self.body, "lifecycle hole"), (
            "Health skill must specifically mention lifecycle holes"
        )

    def test_stub_tag_and_marker(self):
        """Stub notes must have stub tag and explicit marker."""
        assert _contains_all(self.body, "stub", "tag"), (
            "Health skill must require stub tag"
        )
        assert _contains_any(
            self.body, "stub note", "stub marker", "needs enrichment"
        ), "Health skill must require explicit stub marker"

    def test_read_before_link(self):
        """Agent must read_concept before enriching or linking."""
        assert _contains_any(
            self.body, "read_concept", "read both"
        ), "Health skill must require read_concept before linking"
        # Must require reading before enriching
        assert _contains_any(
            self.body, "before enriching", "before enrich"
        ), "Health skill must require reading before enriching"
        # Must emphasize that searching is not reading
        assert _contains_any(
            self.body, "searching is not reading"
        ), "Health skill must emphasize that searching is not reading"

    def test_additive_two_sided_moc_wiring(self):
        """Mutable notes must use Members and MOCs sections on both sides."""
        assert _contains_all(
            self.body, "type: concept", "type: synthesis", "type: moc",
            "members", "mocs", "maintain both sides"
        ), "Health skill must require two-sided wiring for mutable notes"

    def test_source_moc_wiring_is_one_sided(self):
        """Immutable sources can only be added from the MOC side."""
        assert _contains_all(
            self.body, "type: source", "enrich only", "immutable",
            "expected one-sided membership", "not a lint error"
        ), "Health skill must document the immutable-source MOC exception"

    def test_immutable_sources_supplemental_not_enrich(self):
        """Incomplete sources must get supplemental note, not enrichment."""
        # Must declare sources immutable
        assert _contains_any(
            self.body, "immutable", "do not enrich", "never enrich"
        ), "Health skill must declare source notes immutable"
        # Must propose supplemental/replacement (not generic "new")
        assert _contains_any(
            self.body, "supplemental", "replacement"
        ), "Health skill must propose supplemental or replacement source"

    def test_related_section_convention(self):
        """Related sections must follow the exact convention."""
        assert _contains_any(self.body, "## related"), (
            "Health skill must define the ## Related section convention"
        )
        assert _contains_any(
            self.body, "one-line explanation", "one sentence explaining"
        ), "Health skill must require directional explanation in Related links"

    def test_contradicted_by_convention(self):
        """Contradiction annotations must follow the spec-aligned convention."""
        assert _contains_any(self.body, "contradicted by"), (
            "Health skill must use 'Contradicted by' convention for contradictions"
        )
        assert _contains_any(self.body, "annotation", "not a resolution"), (
            "Health skill must clarify contradiction is an annotation, not resolution"
        )

    def test_older_updated_tie_rule(self):
        """Contradiction annotation must target older note; ties annotate both."""
        assert _contains_any(self.body, "older", "updated"), (
            "Health skill must reference older updated timestamp for contradiction targeting"
        )
        assert _contains_any(self.body, "tie", "annotate both"), (
            "Health skill must specify tie-breaking rule for equal timestamps"
        )

    def test_supplemental_source_distinct_slug(self):
        """Supplemental sources must have distinct slug/title and dedup query."""
        # "distinct slug and title" spans a line break, check concepts separately
        assert _contains_all(self.body, "distinct", "slug", "title"), (
            "Health skill must require distinct slug/title for supplemental sources"
        )
        assert _contains_any(self.body, "dedup", "query_knowledge"), (
            "Health skill must require dedup query before creating supplemental source"
        )

    def test_report_template_headings_in_order(self):
        """Report template must retain expected section headings in order."""
        headings = [
            "lint (mechanical)",
            "taxonomy issues",
            "contradictions found",
            "stale / superseded claims",
            "source completeness",
            "missing concepts",
            "missing cross-references",
            "data gaps",
        ]
        lower = self.body.lower()
        # Scope to report template section (after "## Health Check Results")
        template_start = lower.find("## health check results")
        assert template_start != -1, (
            "Health skill must have '## Health Check Results' section"
        )
        report = lower[template_start:]
        positions = []
        for h in headings:
            assert h in report, f"Health report template missing heading: {h}"
            positions.append(report.index(h))
        assert positions == sorted(positions), (
            "Health check report headings must appear in the specified order"
        )

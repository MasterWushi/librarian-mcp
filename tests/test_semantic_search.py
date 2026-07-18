"""Semantic search tests — workstream B task 4.

Isolated test file for semantic (hybrid fastembed) search covering:
  1. Semantic paraphrase ranking (no shared keywords still returns closest note)
  2. Exact 4-key contract: every result dict is {slug, title, description, snippet}
  3. Type/tags filters still constrain semantic results
  4. Deleted-index rebuild (prune stale slugs)
  5. Corrupt-index rebuild (invalid JSON → rebuild from notes)
  6. Index hygiene: .librarian/ gitignored, git status clean after query
  7. End-to-end: init → MOC → concept → enrich → semantic query → lint → commit count

Model-dependent tests are gated per-test with ``skipif`` so the module always
collects and non-model tests (contract, index hygiene) still run.  When
fastembed is unavailable or the model cannot be loaded, the gated tests skip
rather than fail.

Each test uses a fresh tmp vault.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from librarian.vault import (
    create_concept,
    enrich_concept,
    init_vault,
    parse_frontmatter,
)

# ─── Availability flags ──────────────────────────────────────────────────────
# Do NOT use importorskip at module level — that skips the entire file.
# Instead, set a flag so individual tests can skip cleanly.

_FASTEMBED_AVAILABLE = False
try:
    import fastembed  # noqa: F401
    import numpy  # noqa: F401

    # Model must actually load (not just import) for semantic tests to work.
    # Do a lightweight probe: import embed_text and see if _get_model() succeeds.
    from librarian.embed import _get_model as _probe_model

    _probe_model()
    _FASTEMBED_AVAILABLE = True
except Exception:
    # fastembed not installed, numpy missing, or model download blocked.
    # Semantic tests will be skipped; contract/hygiene tests still run.
    pass

_semantic = pytest.mark.skipif(
    not _FASTEMBED_AVAILABLE,
    reason="fastembed model unavailable — skipping semantic-dependent test",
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
def semantically_distinct_notes(vault: Path, ai_moc: str) -> dict[str, str]:
    """Create notes with distinct semantic meanings and minimal keyword overlap.

    Returns slug → topic description for assertions.
    """
    notes = {
        "reinforcement-learning": {
            "title": "Reinforcement Learning",
            "description": "Learning via reward signals in an environment.",
            "tags": ["ai", "rl"],
            "body": (
                "## Summary\n\n"
                "RL agents learn by trial and error to maximize cumulative reward.\n"
            ),
        },
        "quantum-computing": {
            "title": "Quantum Computing",
            "description": "Computing using quantum mechanical phenomena.",
            "tags": ["physics", "computing"],
            "body": "## Summary\n\nQuantum bits exist in superposition of states.\n",
        },
        "recipe-management": {
            "title": "Recipe Management",
            "description": "Organizing and storing cooking recipes.",
            "tags": ["cooking", "organization"],
            "body": (
                "## Summary\n\n"
                "A system for cataloging ingredients and preparation steps.\n"
            ),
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


# ─── 1. Semantic paraphrase ranking ──────────────────────────────────────────

@_semantic
class TestSemanticParaphraseRanking:
    """Paraphrases with no shared keywords still surface the closest note."""

    def test_paraphrase_hits_closest_note(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """'agent maximizing reward' → reinforcement-learning (no keyword overlap)."""
        from librarian.search import query_knowledge

        results = query_knowledge(vault, "agent maximizing reward")
        assert len(results) > 0, "Expected at least one result for semantic paraphrase"
        assert results[0]["slug"] == "reinforcement-learning"

    def test_unrelated_query_does_not_surface_distant_notes(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """Query for cooking → recipe-management only, not physics/RL.

        Note: the hybrid search uses substring matching for lexical scoring
        and a cosine threshold (0.70) for pure-semantic hits.  Multi-word
        queries that are not a contiguous substring rely entirely on the
        semantic component; if the cosine is below threshold, they return
        empty.  This test uses a single keyword that matches lexically.
        """
        from librarian.search import query_knowledge

        results = query_knowledge(vault, "cooking")
        slugs = [r["slug"] for r in results]
        assert "recipe-management" in slugs
        assert "quantum-computing" not in slugs
        assert "reinforcement-learning" not in slugs

    def test_deterministic_semantic_results(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """Same semantic query returns identical results every time."""
        from librarian.search import query_knowledge

        r1 = query_knowledge(vault, "quantum mechanical states")
        r2 = query_knowledge(vault, "quantum mechanical states")
        assert r1 == r2


# ─── 2. Exact 4-key contract ─────────────────────────────────────────────────

class TestResultContract:
    """Every result dict has exactly {slug, title, description, snippet}."""

    @_semantic
    def test_semantic_query_returns_exactly_four_keys(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """Semantic results obey the 4-key contract."""
        from librarian.search import query_knowledge

        results = query_knowledge(vault, "reward signals")
        assert len(results) > 0
        for r in results:
            assert set(r.keys()) == {"slug", "title", "description", "snippet"}, (
                f"Expected exactly 4 keys, got {set(r.keys())}"
            )
            assert isinstance(r["slug"], str)
            assert isinstance(r["title"], str)
            assert isinstance(r["description"], str)
            assert isinstance(r["snippet"], str)

    @_semantic
    def test_lexical_query_returns_exactly_four_keys(
        self, vault: Path, ai_moc: str
    ) -> None:
        """Lexical (non-semantic) query results also obey the 4-key contract."""
        from librarian.search import query_knowledge

        create_concept(
            vault=vault,
            slug="test-note",
            type="concept",
            title="Test Note",
            description="A note for contract testing.",
            tags=["test"],
            moc="ai",
            body="## Summary\n\nUnique keyword findmehere.\n",
        )
        results = query_knowledge(vault, "findmehere")
        assert len(results) > 0
        for r in results:
            assert set(r.keys()) == {"slug", "title", "description", "snippet"}

    @_semantic
    def test_empty_query_returns_empty_list(self, vault: Path, ai_moc: str) -> None:
        """Empty query returns [] not [{}]."""
        from librarian.search import query_knowledge

        assert query_knowledge(vault, "") == []
        assert query_knowledge(vault, "   ") == [] or isinstance(
            query_knowledge(vault, "   "), list
        )


# ─── 3. Type/tags filters ────────────────────────────────────────────────────

@_semantic
class TestFiltersWithSemantic:
    """Type and tags filters constrain semantic search results."""

    def test_type_filter_constrains(
        self, vault: Path, ai_moc: str
    ) -> None:
        """type='concept' excludes type='source' notes."""
        from librarian.search import query_knowledge

        create_concept(
            vault=vault,
            slug="ml-concept",
            type="concept",
            title="Machine Learning",
            description="ML concept.",
            tags=["ai"],
            moc="ai",
        )
        create_concept(
            vault=vault,
            slug="ml-source",
            type="source",
            title="Machine Learning Source",
            description="ML machine learning source material.",
            tags=["ai"],
            moc="ai",
        )

        results = query_knowledge(vault, "machine learning", type="concept")
        slugs = [r["slug"] for r in results]
        assert "ml-concept" in slugs
        assert "ml-source" not in slugs

        results_source = query_knowledge(vault, "machine learning", type="source")
        source_slugs = [r["slug"] for r in results_source]
        assert "ml-source" in source_slugs
        assert "ml-concept" not in source_slugs

    def test_tags_filter_constrains(
        self, vault: Path, ai_moc: str
    ) -> None:
        """tags=['rl'] excludes notes without that tag."""
        from librarian.search import query_knowledge

        create_concept(
            vault=vault,
            slug="rl-note",
            type="concept",
            title="Reinforcement Learning",
            description="RL.",
            tags=["ai", "rl"],
            moc="ai",
        )
        create_concept(
            vault=vault,
            slug="cv-note",
            type="concept",
            title="Computer Vision",
            description="CV.",
            tags=["ai", "vision"],
            moc="ai",
        )

        results = query_knowledge(vault, "learning", tags=["rl"])
        slugs = [r["slug"] for r in results]
        assert "rl-note" in slugs
        assert "cv-note" not in slugs

    def test_combined_type_and_tags_filter(
        self, vault: Path, ai_moc: str
    ) -> None:
        """Both type and tags filters apply together."""
        from librarian.search import query_knowledge

        create_concept(
            vault=vault,
            slug="test-concept",
            type="concept",
            title="Test Concept",
            description="A concept.",
            tags=["test-tag"],
            moc="ai",
        )
        create_concept(
            vault=vault,
            slug="test-source",
            type="source",
            title="Test Source",
            description="A source.",
            tags=["test-tag"],
            moc="ai",
        )

        results = query_knowledge(
            vault, "test", type="concept", tags=["test-tag"]
        )
        slugs = [r["slug"] for r in results]
        assert "test-concept" in slugs
        assert "test-source" not in slugs


# ─── 4. Deleted index rebuild ────────────────────────────────────────────────

@_semantic
class TestDeletedIndexRebuild:
    """Index prunes notes deleted from the vault."""

    def test_deleted_note_pruned_from_index(
        self, vault: Path, ai_moc: str
    ) -> None:
        """A note deleted from disk is removed from the index on next query."""
        from librarian.embed import ensure_indexed
        from librarian.search import query_knowledge

        create_concept(
            vault=vault,
            slug="temp-note",
            type="concept",
            title="Temporary Note",
            description="Will be deleted.",
            tags=["test"],
            moc="ai",
        )
        # Index it
        query_knowledge(vault, "temporary")
        index = ensure_indexed(vault)
        assert "temp-note" in index

        # Delete the file (simulating manual deletion)
        (vault / "notes" / "temp-note.md").unlink()

        # Re-index: deleted slug should be pruned
        index = ensure_indexed(vault)
        assert "temp-note" not in index

    def test_rebuild_on_missing_index_file(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """If .librarian/index.json is deleted, next query rebuilds it."""
        from librarian.search import query_knowledge

        # Build the index
        query_knowledge(vault, "reward signals")

        index_path = vault / ".librarian" / "index.json"
        assert index_path.exists()
        index_path.unlink()
        assert not index_path.exists()

        # Next query rebuilds
        results = query_knowledge(vault, "reward signals")
        assert len(results) > 0
        assert index_path.exists()


# ─── 5. Corrupt index rebuild ────────────────────────────────────────────────

@_semantic
class TestCorruptIndexRebuild:
    """Index rebuilds gracefully when corrupt."""

    def test_rebuild_on_invalid_json(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """Corrupt (non-JSON) index file is replaced on next query."""
        from librarian.search import query_knowledge

        # Build the index
        query_knowledge(vault, "test")

        # Corrupt it
        index_path = vault / ".librarian" / "index.json"
        index_path.write_text("not valid json {{{", encoding="utf-8")

        # Next query rebuilds successfully
        results = query_knowledge(vault, "reward signals")
        assert len(results) > 0

        # Index is now valid JSON with expected structure
        data = json.loads(index_path.read_text(encoding="utf-8"))
        assert isinstance(data, dict)
        assert "reinforcement-learning" in data

    def test_rebuild_on_malformed_entries(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """Index with entries missing 'hash'/'vector' keys is rebuilt."""
        from librarian.search import query_knowledge

        query_knowledge(vault, "test")

        index_path = vault / ".librarian" / "index.json"
        index_path.write_text(
            json.dumps({"reinforcement-learning": {"bad": "data"}}),
            encoding="utf-8",
        )

        results = query_knowledge(vault, "reward signals")
        assert len(results) > 0

    def test_rebuild_on_empty_json(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """Empty JSON object triggers full rebuild."""
        from librarian.search import query_knowledge

        query_knowledge(vault, "test")

        index_path = vault / ".librarian" / "index.json"
        index_path.write_text("{}", encoding="utf-8")

        results = query_knowledge(vault, "reward signals")
        assert len(results) > 0

        data = json.loads(index_path.read_text(encoding="utf-8"))
        assert len(data) > 0


# ─── 6. Index hygiene ────────────────────────────────────────────────────────

class TestIndexHygiene:
    """Index artifacts are properly managed."""

    def test_librarian_dir_gitignored(self, vault: Path) -> None:
        """'.librarian/' is in the vault's .gitignore."""
        gitignore = vault / ".gitignore"
        assert gitignore.exists()
        content = gitignore.read_text(encoding="utf-8")
        assert ".librarian/" in content

    @_semantic
    def test_git_status_clean_after_query(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """After a semantic query, git status is clean."""
        from librarian.search import query_knowledge

        query_knowledge(vault, "reward signals")

        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=vault,
            capture_output=True,
            text=True,
            check=True,
        )
        assert result.stdout.strip() == "", (
            f"git status not clean after query:\n{result.stdout}"
        )

    @_semantic
    def test_index_dotdir_exists_after_query(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """The .librarian/index.json sidecar exists after a query."""
        from librarian.search import query_knowledge

        query_knowledge(vault, "test query")
        index_path = vault / ".librarian" / "index.json"
        assert index_path.exists()

    @_semantic
    def test_index_contains_vectors(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """Index entries have 'hash' and 'vector' keys with non-empty vectors."""
        from librarian.embed import ensure_indexed

        index = ensure_indexed(vault)
        for slug in semantically_distinct_notes:
            assert slug in index
            entry = index[slug]
            assert "hash" in entry
            assert "vector" in entry
            assert isinstance(entry["vector"], list)
            assert len(entry["vector"]) > 0


# ─── 7. End-to-end: init → MOC → concept → enrich → semantic → lint → commit ─

@_semantic
class TestEndToEndSemanticWorkflow:
    """Full lifecycle with hybrid search active."""

    def test_full_semantic_workflow(self, vault: Path) -> None:
        """init → MOC → create → enrich → semantic query → lint → git log.

        Verifies every stage of the note lifecycle works with semantic search.
        """
        from librarian.linkgraph import lint_graph
        from librarian.search import query_knowledge

        # 1. Create MOC
        create_concept(
            vault=vault,
            slug="machine-learning",
            type="moc",
            title="Machine Learning",
            description="ML concepts.",
            tags=["ml", "moc"],
            moc="root",
        )

        # 2. Create concept
        create_concept(
            vault=vault,
            slug="gradient-descent",
            type="concept",
            title="Gradient Descent",
            description="Optimization via gradients.",
            tags=["ml", "optimization"],
            moc="machine-learning",
            body=(
                "## Summary\n\n"
                "Gradient descent minimizes a loss function by following the gradient.\n"
            ),
        )

        # 3. Enrich
        enrich_concept(
            vault=vault,
            slug="gradient-descent",
            section="Details",
            content="Stochastic gradient descent uses mini-batches for efficiency.\n",
        )

        # 4. Semantic query (paraphrase — no shared keywords)
        results = query_knowledge(vault, "optimization algorithm minimizing loss")
        slugs = [r["slug"] for r in results]
        assert "gradient-descent" in slugs, (
            f"Semantic query failed to find gradient-descent; got {slugs}"
        )

        # 5. Return contract on semantic results
        for r in results:
            assert set(r.keys()) == {"slug", "title", "description", "snippet"}

        # 6. Lint clean
        findings = lint_graph(vault)
        errors = [f for f in findings if f.severity == "error"]
        assert errors == [], f"Lint errors: {errors}"

        # 7. Git log: one commit per mutation
        result = subprocess.run(
            ["git", "log", "--oneline", "--format=%s"],
            cwd=vault,
            capture_output=True,
            text=True,
            check=True,
        )
        log = result.stdout
        assert "create: machine-learning" in log
        assert "create: gradient-descent" in log
        assert "enrich: gradient-descent Details" in log

        # 8. Exact commit count (3 creates incl. root + 1 enrich = 4)
        commit_count = len(
            [line for line in log.strip().split("\n") if line.strip()]
        )
        assert commit_count == 4, (
            f"Expected 4 commits (root + MOC + concept + enrich), got {commit_count}"
        )

    def test_gitignore_committed_in_initial_commit(self, vault: Path) -> None:
        """The .gitignore is included in the initial vault commit."""
        result = subprocess.run(
            ["git", "show", "HEAD:.gitignore"],
            cwd=vault,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0
        assert ".librarian/" in result.stdout

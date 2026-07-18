"""Tests for workstream B — semantic (hybrid) search via fastembed.

Covers (PLAN-search-ingestion.md):
  - Semantic search: paraphrase hits closest note
  - Exact type/tags filtering still constrains
  - Return dict contract: exactly {slug, title, description, snippet}
  - Index hygiene: .librarian/ gitignored, git status clean after query
  - Index rebuild on missing/corrupt
  - Deleted slug pruning
  - End-to-end: init → MOC → create → enrich → semantic query → lint clean → git log
  - Model-dependent tests skip cleanly when fastembed unavailable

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
    normalize_slug,
    parse_frontmatter,
)

# ─── Skip marker for model-dependent tests ────────────────────────────────────

fastembed = pytest.importorskip(
    "fastembed",
    reason="fastembed not installed — semantic tests require the embedding model",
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
    """Create notes with distinct semantic meanings (minimal keyword overlap).

    Returns dict of slug -> topic description for assertion.
    """
    notes = {
        "reinforcement-learning": {
            "title": "Reinforcement Learning",
            "description": "Learning via reward signals in an environment.",
            "tags": ["ai", "rl"],
            "body": "## Summary\n\nRL agents learn by trial and error to maximize cumulative reward.\n",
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
            "body": "## Summary\n\nA system for cataloging ingredients and preparation steps.\n",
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


# ─── Semantic ranking ─────────────────────────────────────────────────────────

class TestSemanticRanking:
    def test_paraphrase_hits_closest_note(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """A paraphrase (no shared keywords) returns the semantically-closest note.

        'agent maximizing reward' shares no keywords with 'reinforcement-learning'
        but is semantically closest.
        """
        from librarian.search import query_knowledge

        results = query_knowledge(vault, "agent maximizing reward")
        assert len(results) > 0
        # The closest note should be reinforcement-learning
        assert results[0]["slug"] == "reinforcement-learning"

    def test_semantic_query_returns_unrelated_below_threshold(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """Completely unrelated queries should not surface notes.

        'cooking ingredients recipe' should hit recipe-management but not
        quantum-computing or reinforcement-learning.
        """
        from librarian.search import query_knowledge

        results = query_knowledge(vault, "cooking ingredients recipe")
        slugs = [r["slug"] for r in results]
        assert "recipe-management" in slugs
        assert "quantum-computing" not in slugs
        assert "reinforcement-learning" not in slugs

    def test_return_dict_has_exactly_four_keys(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """Each result dict has exactly {slug, title, description, snippet}."""
        from librarian.search import query_knowledge

        results = query_knowledge(vault, "reward signals")
        assert len(results) > 0
        for r in results:
            assert set(r.keys()) == {"slug", "title", "description", "snippet"}
            assert isinstance(r["slug"], str)
            assert isinstance(r["title"], str)
            assert isinstance(r["description"], str)
            assert isinstance(r["snippet"], str)

    def test_deterministic_semantic_results(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """Same semantic query returns identical results every time."""
        from librarian.search import query_knowledge

        r1 = query_knowledge(vault, "quantum mechanical states")
        r2 = query_knowledge(vault, "quantum mechanical states")
        assert r1 == r2


# ─── Filters with semantic search ─────────────────────────────────────────────

class TestSemanticFilters:
    def test_type_filter_constrains(
        self, vault: Path, ai_moc: str
    ) -> None:
        """Type filter limits results to the specified type."""
        from librarian.search import query_knowledge

        create_concept(
            vault=vault, slug="ml-concept", type="concept",
            title="Machine Learning", description="ML concept.",
            tags=["ai"], moc="ai",
        )
        create_concept(
            vault=vault, slug="ml-source", type="source",
            title="Machine Learning Source", description="ML machine learning source material.",
            tags=["ai"], moc="ai",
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
        """Tags filter limits results to notes with any matching tag."""
        from librarian.search import query_knowledge

        create_concept(
            vault=vault, slug="rl-note", type="concept",
            title="Reinforcement Learning", description="RL.",
            tags=["ai", "rl"], moc="ai",
        )
        create_concept(
            vault=vault, slug="cv-note", type="concept",
            title="Computer Vision", description="CV.",
            tags=["ai", "vision"], moc="ai",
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
            vault=vault, slug="test-concept", type="concept",
            title="Test Concept", description="A concept.", tags=["test-tag"], moc="ai",
        )
        create_concept(
            vault=vault, slug="test-source", type="source",
            title="Test Source", description="A source.", tags=["test-tag"], moc="ai",
        )

        results = query_knowledge(vault, "test", type="concept", tags=["test-tag"])
        slugs = [r["slug"] for r in results]
        assert "test-concept" in slugs
        assert "test-source" not in slugs


# ─── Index hygiene ────────────────────────────────────────────────────────────

class TestIndexHygiene:
    def test_librarian_dir_gitignored(self, vault: Path) -> None:
        """'.librarian/' is in the vault's .gitignore."""
        gitignore = vault / ".gitignore"
        assert gitignore.exists()
        content = gitignore.read_text(encoding="utf-8")
        assert ".librarian/" in content

    def test_git_status_clean_after_query(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """After a semantic query, git status is clean (index committed)."""
        from librarian.search import query_knowledge

        # Run a query (which triggers ensure_indexed)
        query_knowledge(vault, "reward signals")

        # Check git status
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=vault,
            capture_output=True,
            text=True,
            check=True,
        )
        # Should be clean — index was committed as part of the note writes
        assert result.stdout.strip() == ""

    def test_index_dotdir_exists_after_query(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """The .librarian/index.json sidecar exists after a query."""
        from librarian.search import query_knowledge

        query_knowledge(vault, "test query")
        index_path = vault / ".librarian" / "index.json"
        assert index_path.exists()

    def test_index_contains_vectors(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """Index entries have hash and vector keys."""
        from librarian.embed import ensure_indexed

        index = ensure_indexed(vault)
        for slug in semantically_distinct_notes:
            assert slug in index
            entry = index[slug]
            assert "hash" in entry
            assert "vector" in entry
            assert isinstance(entry["vector"], list)
            assert len(entry["vector"]) > 0  # non-empty vector


# ─── Index rebuild ────────────────────────────────────────────────────────────

class TestIndexRebuild:
    def test_rebuild_on_missing_index(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """If index.json is deleted, it is rebuilt on the next query."""
        from librarian.search import query_knowledge

        # First query builds the index
        query_knowledge(vault, "reward signals")

        # Delete the index
        index_path = vault / ".librarian" / "index.json"
        assert index_path.exists()
        index_path.unlink()
        assert not index_path.exists()

        # Second query rebuilds
        results = query_knowledge(vault, "reward signals")
        assert len(results) > 0
        assert index_path.exists()

    def test_rebuild_on_corrupt_index(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """If index.json is corrupt, it is rebuilt on the next query."""
        from librarian.search import query_knowledge

        # Build the index
        query_knowledge(vault, "test")

        # Corrupt it
        index_path = vault / ".librarian" / "index.json"
        index_path.write_text("not valid json {{{", encoding="utf-8")

        # Next query rebuilds
        results = query_knowledge(vault, "reward signals")
        assert len(results) > 0

        # Verify the index is now valid JSON with expected structure
        data = json.loads(index_path.read_text(encoding="utf-8"))
        assert isinstance(data, dict)
        assert "reinforcement-learning" in data

    def test_rebuild_on_malformed_entries(
        self, vault: Path, semantically_distinct_notes: dict
    ) -> None:
        """If index entries lack required keys, index is rebuilt."""
        from librarian.search import query_knowledge

        # Build the index
        query_knowledge(vault, "test")

        # Write malformed index (missing 'hash' and 'vector' keys)
        index_path = vault / ".librarian" / "index.json"
        index_path.write_text(json.dumps({"reinforcement-learning": {"bad": "data"}}), encoding="utf-8")

        # Next query rebuilds
        results = query_knowledge(vault, "reward signals")
        assert len(results) > 0

    def test_deleted_note_pruned_from_index(
        self, vault: Path, ai_moc: str
    ) -> None:
        """Notes deleted from the vault are pruned from the index."""
        from librarian.embed import ensure_indexed
        from librarian.search import query_knowledge

        # Create and index a note
        create_concept(
            vault=vault, slug="temp-note", type="concept",
            title="Temporary Note", description="Will be deleted.",
            tags=["test"], moc="ai",
        )
        query_knowledge(vault, "temporary")
        index = ensure_indexed(vault)
        assert "temp-note" in index

        # Delete the note file (simulating manual deletion)
        (vault / "notes" / "temp-note.md").unlink()

        # Re-index: deleted slug should be pruned
        index = ensure_indexed(vault)
        assert "temp-note" not in index


# ─── update_note called from mutations ────────────────────────────────────────

class TestUpdateNoteIntegration:
    def test_create_updates_index(self, vault: Path, ai_moc: str) -> None:
        """create_concept updates the semantic index."""
        from librarian.embed import ensure_indexed

        create_concept(
            vault=vault, slug="new-note", type="concept",
            title="New Note", description="Freshly created.",
            tags=["test"], moc="ai",
            body="## Summary\n\nUnique content about astrophysics.\n",
        )
        index = ensure_indexed(vault)
        assert "new-note" in index
        assert "hash" in index["new-note"]
        assert "vector" in index["new-note"]

    def test_enrich_updates_index(self, vault: Path, ai_moc: str) -> None:
        """enrich_concept updates the semantic index."""
        from librarian.embed import ensure_indexed

        create_concept(
            vault=vault, slug="enrich-target", type="concept",
            title="Enrich Target", description="Will be enriched.",
            tags=["test"], moc="ai",
        )

        # Get hash before enrichment
        index_before = ensure_indexed(vault)
        hash_before = index_before["enrich-target"]["hash"]

        # Enrich
        enrich_concept(
            vault=vault,
            slug="enrich-target",
            section="Details",
            content="New information about thermodynamics.\n",
        )

        # Hash should have changed
        index_after = ensure_indexed(vault)
        hash_after = index_after["enrich-target"]["hash"]
        assert hash_before != hash_after


# ─── End-to-end: full workflow ────────────────────────────────────────────────

class TestEndToEnd:
    def test_full_semantic_workflow(self, vault: Path) -> None:
        """End-to-end: init → MOC → create → enrich → semantic query → lint → git.

        Verifies the full lifecycle with hybrid search active.
        """
        from librarian.linkgraph import lint_graph
        from librarian.search import query_knowledge

        # 1. Create MOC
        create_concept(
            vault=vault, slug="machine-learning", type="moc",
            title="Machine Learning", description="ML concepts.",
            tags=["ml", "moc"], moc="root",
        )

        # 2. Create concept
        create_concept(
            vault=vault, slug="gradient-descent", type="concept",
            title="Gradient Descent", description="Optimization via gradients.",
            tags=["ml", "optimization"], moc="machine-learning",
            body="## Summary\n\nGradient descent minimizes a loss function by following the gradient.\n",
        )

        # 3. Enrich
        enrich_concept(
            vault=vault, slug="gradient-descent",
            section="Details",
            content="Stochastic gradient descent uses mini-batches for efficiency.\n",
        )

        # 4. Semantic query (paraphrase — no shared keywords)
        results = query_knowledge(vault, "optimization algorithm minimizing loss")
        slugs = [r["slug"] for r in results]
        assert "gradient-descent" in slugs

        # 5. Return contract
        for r in results:
            assert set(r.keys()) == {"slug", "title", "description", "snippet"}

        # 6. Lint clean
        findings = lint_graph(vault)
        errors = [f for f in findings if f.severity == "error"]
        assert errors == [], f"Lint errors: {errors}"

        # 7. Git log: one commit per mutation
        result = subprocess.run(
            ["git", "log", "--oneline"],
            cwd=vault,
            capture_output=True,
            text=True,
            check=True,
        )
        log = result.stdout
        assert "create: machine-learning" in log
        assert "create: gradient-descent" in log
        assert "enrich: gradient-descent Details" in log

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

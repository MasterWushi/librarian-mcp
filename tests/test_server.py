"""Integration tests for librarian.server — slice 6.

Uses the FastMCP in-process test client to exercise all six MCP tools
through the public API, verifying:
  - Full workflow: temp vault → init/root → create MOC → create concept →
    enrich → query → lint clean → git commit count.
  - CLI/env vault resolution.
  - Tool error messages are instructive.
  - lint_graph structured output is MCP-serializable (list of dicts).

Each test creates a fresh server instance with its own tmp vault to avoid
cross-test leakage.  Uses asyncio.run() directly to avoid the pytest-asyncio
dependency.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from fastmcp import Client, FastMCP

from librarian.server import _resolve_vault


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _run(coro):
    """Run an async coroutine synchronously."""
    return asyncio.run(coro)


def _git_log(vault: Path) -> list[str]:
    """Return list of commit messages (newest first) from the vault."""
    result = subprocess.run(
        ["git", "log", "--oneline", "--format=%s"],
        cwd=vault,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line.strip() for line in result.stdout.strip().split("\n") if line.strip()]


def _git_count(vault: Path) -> int:
    """Return the total number of commits in the vault."""
    result = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"],
        cwd=vault,
        capture_output=True,
        text=True,
        check=True,
    )
    return int(result.stdout.strip())





# ─── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture()
def vault(tmp_path: Path) -> Path:
    """A tmp directory for use as vault root."""
    return tmp_path / "vault"


@pytest.fixture()
def server(vault: Path, monkeypatch: pytest.MonkeyPatch) -> FastMCP:
    """A fresh server instance wired to the tmp vault."""
    import librarian.server as srv
    monkeypatch.setattr(srv, "_vault", vault)
    from librarian.vault import init_vault
    init_vault(vault)
    return srv.mcp


# ─── Full workflow: temp vault → init → MOC → concept → enrich → query → lint ─

class TestFullWorkflow:
    def test_end_to_end(self, vault: Path, server: FastMCP) -> None:
        """Complete lifecycle through MCP tools.

        Steps:
          1. Verify vault was initialized (root MOC exists, git repo exists).
          2. Create a MOC (ai) anchored to root.
          3. Create a concept (reinforcement-learning) under ai.
          4. Enrich the concept.
          5. Query for the enriched content.
          6. Lint the graph — must be clean.
          7. Verify git log: one commit per mutation.
        """
        async def _run_workflow():
            client = Client(server)
            async with client:
                # ── 1. Verify initialization ──────────────────────────────
                seed_result = await client.call_tool("get_vault_seed")
                seed_text = str(seed_result.data)
                assert "Root" in seed_text, f"Expected 'Root' in seed, got: {seed_text}"
                assert ".git" in os.listdir(vault), ".git dir missing"

                # ── 2. Create AI MOC under root ──────────────────────────
                result = await client.call_tool(
                    "create_concept",
                    {
                        "slug": "ai",
                        "type": "moc",
                        "title": "Artificial Intelligence",
                        "description": "MOC for AI concepts.",
                        "tags": ["ai", "moc"],
                        "moc": "root",
                    },
                )
                assert "Created note 'ai'" in str(result.data)
                assert (vault / "notes" / "ai.md").exists()

                # ── 3. Create concept under AI MOC ───────────────────────
                result = await client.call_tool(
                    "create_concept",
                    {
                        "slug": "reinforcement-learning",
                        "type": "concept",
                        "title": "Reinforcement Learning",
                        "description": "Learning via reward signals.",
                        "tags": ["ai", "rl", "training"],
                        "moc": "ai",
                        "body": "## Summary\n\nRL is a paradigm.\n",
                    },
                )
                assert "Created note 'reinforcement-learning'" in str(result.data)
                rl_path = vault / "notes" / "reinforcement-learning.md"
                assert rl_path.exists()
                rl_content = rl_path.read_text()
                assert "## MOCs" in rl_content
                assert "[Artificial Intelligence](ai.md)" in rl_content
                # MOC should link back
                ai_content = (vault / "notes" / "ai.md").read_text()
                assert "reinforcement-learning.md" in ai_content

                # ── 4. Enrich the concept ────────────────────────────────
                result = await client.call_tool(
                    "enrich_concept",
                    {
                        "slug": "reinforcement-learning",
                        "section": "Details",
                        "content": "RL agents learn by trial and error.",
                    },
                )
                assert "Enriched note 'reinforcement-learning'" in str(result.data)
                assert "Details" in rl_path.read_text()
                assert "trial and error" in rl_path.read_text()

                # ── 5. Query for enriched content ────────────────────────
                result = await client.call_tool(
                    "query_knowledge",
                    {"query": "trial and error"},
                )
                assert isinstance(result.data, list)
                slugs = [r["slug"] for r in result.data]
                assert "reinforcement-learning" in slugs

                # ── 6. Lint — must be clean ─────────────────────────────
                result = await client.call_tool("lint_graph")
                # lint_graph returns list[dict]; empty list = clean
                assert result.data == []

                # ── 7. Verify git commit count ──────────────────────────
                messages = _git_log(vault)
                assert "create: root" in messages
                assert "create: ai" in messages
                assert "create: reinforcement-learning" in messages
                assert "enrich: reinforcement-learning Details" in messages
                assert len(messages) == 4

        _run(_run_workflow())


# ─── CLI/env vault resolution ────────────────────────────────────────────────

class TestVaultResolution:
    def test_cli_arg_precedence(self, tmp_path: Path) -> None:
        """--vault CLI arg takes precedence over env var."""
        cli_vault = tmp_path / "cli_vault"
        env_vault = tmp_path / "env_vault"
        with patch.dict(os.environ, {"LIBRARIAN_VAULT": str(env_vault)}):
            resolved = _resolve_vault(["--vault", str(cli_vault)])
        assert resolved == cli_vault.resolve()

    def test_env_var_fallback(self, tmp_path: Path) -> None:
        """LIBRARIAN_VAULT env var is used when --vault is absent."""
        env_vault = tmp_path / "env_vault"
        with patch.dict(os.environ, {"LIBRARIAN_VAULT": str(env_vault)}):
            resolved = _resolve_vault([])
        assert resolved == env_vault.resolve()

    def test_neither_raises(self, tmp_path: Path) -> None:
        """Clear error when neither CLI arg nor env var is set."""
        with patch.dict(os.environ, {}, clear=True):
            os.environ.pop("LIBRARIAN_VAULT", None)
            with pytest.raises(SystemExit):
                _resolve_vault([])

    def test_cli_arg_expanded(self, tmp_path: Path) -> None:
        """~ in --vault path is expanded."""
        with patch.dict(os.environ, {}, clear=True):
            os.environ.pop("LIBRARIAN_VAULT", None)
            resolved = _resolve_vault(["--vault", "~/test-vault"])
            assert "~" not in str(resolved)

    def test_env_var_expanded(self, tmp_path: Path) -> None:
        """~ in LIBRARIAN_VAULT is expanded."""
        with patch.dict(os.environ, {"LIBRARIAN_VAULT": "~/test-vault"}):
            resolved = _resolve_vault([])
            assert "~" not in str(resolved)


# ─── Tool error messages are instructive ─────────────────────────────────────

class TestInstructiveErrors:
    def test_missing_moc_error(self, vault: Path, server: FastMCP) -> None:
        """create_concept with nonexistent MOC gives instructive error."""
        async def _test():
            client = Client(server)
            async with client:
                with pytest.raises(Exception, match="Create the MOC explicitly first"):
                    await client.call_tool(
                        "create_concept",
                        {
                            "slug": "test",
                            "type": "concept",
                            "title": "Test",
                            "description": "Test.",
                            "tags": ["test"],
                            "moc": "nonexistent",
                        },
                    )
        _run(_test())

    def test_dedup_error_lists_slugs(self, vault: Path, server: FastMCP) -> None:
        """create_concept duplicate gives matching slugs + enrich/force hint."""
        async def _test():
            client = Client(server)
            async with client:
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "ai",
                        "type": "moc",
                        "title": "AI",
                        "description": "AI MOC.",
                        "tags": ["ai", "moc"],
                        "moc": "root",
                    },
                )
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "machine-learning",
                        "type": "concept",
                        "title": "Machine Learning",
                        "description": "ML.",
                        "tags": ["ai"],
                        "moc": "ai",
                    },
                )
                with pytest.raises(Exception, match="machine-learning.*Enrich.*force=true"):
                    await client.call_tool(
                        "create_concept",
                        {
                            "slug": "machine-learning",
                            "type": "concept",
                            "title": "ML Again",
                            "description": "Dup.",
                            "tags": ["ai"],
                            "moc": "ai",
                        },
                    )
        _run(_test())

    def test_source_immutable_error(self, vault: Path, server: FastMCP) -> None:
        """enrich_concept on source note gives immutability error."""
        async def _test():
            client = Client(server)
            async with client:
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "ai",
                        "type": "moc",
                        "title": "AI",
                        "description": "AI MOC.",
                        "tags": ["ai", "moc"],
                        "moc": "root",
                    },
                )
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "expert-source",
                        "type": "source",
                        "title": "Expert Source",
                        "description": "Raw source.",
                        "tags": ["ai"],
                        "moc": "ai",
                    },
                )
                with pytest.raises(Exception, match="(?i)source.*immutable"):
                    await client.call_tool(
                        "enrich_concept",
                        {
                            "slug": "expert-source",
                            "section": "Summary",
                            "content": "Trying to enrich.",
                        },
                    )
        _run(_test())

    def test_missing_note_error(self, vault: Path, server: FastMCP) -> None:
        """read_concept on missing note gives instructive error."""
        async def _test():
            client = Client(server)
            async with client:
                with pytest.raises(Exception, match="does not exist"):
                    await client.call_tool("read_concept", {"slug": "nonexistent"})
        _run(_test())


# ─── lint_graph structured output ────────────────────────────────────────────

class TestLintGraphOutput:
    def test_lint_returns_list_of_dicts(self, vault: Path, server: FastMCP) -> None:
        """lint_graph output is MCP-serializable (list of dicts with expected keys)."""
        async def _test():
            client = Client(server)
            async with client:
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "ai",
                        "type": "moc",
                        "title": "AI",
                        "description": "AI MOC.",
                        "tags": ["ai", "moc"],
                        "moc": "root",
                    },
                )
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "test",
                        "type": "concept",
                        "title": "Test",
                        "description": "Test.",
                        "tags": ["test"],
                        "moc": "ai",
                        "body": "See [Missing](nonexistent.md).\n",
                    },
                )
                result = await client.call_tool("lint_graph")
                assert isinstance(result.data, list)
                for item in result.data:
                    assert isinstance(item, dict)
                    assert "category" in item
                    assert "severity" in item
                    assert "slug" in item
                    assert "message" in item
        _run(_test())


# ─── get_vault_seed via MCP ──────────────────────────────────────────────────

class TestVaultSeedMCP:
    def test_seed_includes_root(self, vault: Path, server: FastMCP) -> None:
        async def _test():
            client = Client(server)
            async with client:
                result = await client.call_tool("get_vault_seed")
                assert "Root" in str(result.data)
        _run(_test())

    def test_seed_includes_mocs(self, vault: Path, server: FastMCP) -> None:
        async def _test():
            client = Client(server)
            async with client:
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "ai",
                        "type": "moc",
                        "title": "AI",
                        "description": "AI MOC.",
                        "tags": ["ai", "moc"],
                        "moc": "root",
                    },
                )
                result = await client.call_tool("get_vault_seed")
                assert "AI" in str(result.data)
        _run(_test())


# ─── query_knowledge via MCP ─────────────────────────────────────────────────

class TestQueryKnowledgeMCP:
    def test_query_finds_created_note(self, vault: Path, server: FastMCP) -> None:
        async def _test():
            client = Client(server)
            async with client:
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "ai",
                        "type": "moc",
                        "title": "AI",
                        "description": "AI MOC.",
                        "tags": ["ai", "moc"],
                        "moc": "root",
                    },
                )
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "machine-learning",
                        "type": "concept",
                        "title": "Machine Learning",
                        "description": "A field of AI.",
                        "tags": ["ai", "ml"],
                        "moc": "ai",
                    },
                )
                result = await client.call_tool(
                    "query_knowledge", {"query": "machine learning"}
                )
                assert isinstance(result.data, list)
                slugs = [r["slug"] for r in result.data]
                assert "machine-learning" in slugs
        _run(_test())


# ─── read_concept via MCP ────────────────────────────────────────────────────

class TestReadConceptMCP:
    def test_read_returns_full_note(self, vault: Path, server: FastMCP) -> None:
        async def _test():
            client = Client(server)
            async with client:
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "ai",
                        "type": "moc",
                        "title": "AI",
                        "description": "AI MOC.",
                        "tags": ["ai", "moc"],
                        "moc": "root",
                    },
                )
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "test-note",
                        "type": "concept",
                        "title": "Test Note",
                        "description": "A test.",
                        "tags": ["test"],
                        "moc": "ai",
                        "body": "## Summary\n\nHello world.\n",
                    },
                )
                result = await client.call_tool("read_concept", {"slug": "test-note"})
                text = str(result.data)
                assert "Test Note" in text
                assert "Hello world." in text
                assert "---" in text
        _run(_test())


# ─── Git invariant: one commit per mutation ──────────────────────────────────

class TestGitInvariant:
    def test_one_commit_per_create(self, vault: Path, server: FastMCP) -> None:
        """Each create_concept produces exactly one git commit."""
        async def _test():
            client = Client(server)
            async with client:
                count_before = _git_count(vault)
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "ai",
                        "type": "moc",
                        "title": "AI",
                        "description": "AI MOC.",
                        "tags": ["ai", "moc"],
                        "moc": "root",
                    },
                )
                assert _git_count(vault) == count_before + 1
        _run(_test())

    def test_one_commit_per_enrich(self, vault: Path, server: FastMCP) -> None:
        """Each enrich_concept produces exactly one git commit."""
        async def _test():
            client = Client(server)
            async with client:
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "ai",
                        "type": "moc",
                        "title": "AI",
                        "description": "AI MOC.",
                        "tags": ["ai", "moc"],
                        "moc": "root",
                    },
                )
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "test",
                        "type": "concept",
                        "title": "Test",
                        "description": "Test.",
                        "tags": ["test"],
                        "moc": "ai",
                    },
                )
                count_before = _git_count(vault)
                await client.call_tool(
                    "enrich_concept",
                    {
                        "slug": "test",
                        "section": "Summary",
                        "content": "New content.",
                    },
                )
                assert _git_count(vault) == count_before + 1
        _run(_test())

    def test_no_commit_on_failed_create(self, vault: Path, server: FastMCP) -> None:
        """Failed create_concept (bad type) must not produce a commit."""
        async def _test():
            client = Client(server)
            async with client:
                count_before = _git_count(vault)
                with pytest.raises(Exception):
                    await client.call_tool(
                        "create_concept",
                        {
                            "slug": "bad",
                            "type": "invalid-type",
                            "title": "Bad",
                            "description": "Invalid.",
                            "tags": ["test"],
                            "moc": "root",
                        },
                    )
                assert _git_count(vault) == count_before
        _run(_test())

    def test_no_commit_on_failed_enrich(self, vault: Path, server: FastMCP) -> None:
        """Failed enrich_concept (source immutability) must not produce a commit."""
        async def _test():
            client = Client(server)
            async with client:
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "ai",
                        "type": "moc",
                        "title": "AI",
                        "description": "AI MOC.",
                        "tags": ["ai", "moc"],
                        "moc": "root",
                    },
                )
                await client.call_tool(
                    "create_concept",
                    {
                        "slug": "my-source",
                        "type": "source",
                        "title": "My Source",
                        "description": "Source.",
                        "tags": ["test"],
                        "moc": "ai",
                    },
                )
                count_before = _git_count(vault)
                with pytest.raises(Exception):
                    await client.call_tool(
                        "enrich_concept",
                        {
                            "slug": "my-source",
                            "section": "Summary",
                            "content": "Nope.",
                        },
                    )
                assert _git_count(vault) == count_before
        _run(_test())

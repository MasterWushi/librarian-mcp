"""Librarian MCP Server — six tools wiring domain functions.

Transport: stdio.  Configuration: ``--vault <path>`` CLI arg or
``LIBRARIAN_VAULT`` env var (CLI takes precedence).  Vault is initialized
at startup; clear error if neither source is provided.

Run via:
    librarian                     (console script, see pyproject.toml)
    python -m librarian.server    (__main__ block at bottom)
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

from librarian.linkgraph import lint_graph as _lint_graph
from librarian.search import get_vault_seed as _get_vault_seed
from librarian.search import query_knowledge as _query_knowledge
from librarian.vault import (
    create_concept as _create_concept,
    enrich_concept as _enrich_concept,
    init_vault,
    normalize_slug,
    read_concept as _read_concept,
)

# ─── Server instance ─────────────────────────────────────────────────────────

mcp = FastMCP(
    name="Librarian",
    instructions=(
        "A personal knowledge vault.  Agents call semantic tools instead of "
        "touching files.  The vault is OKF-compliant Markdown, git-backed.\n"
        "\n"
        "Invariants (always enforced server-side):\n"
        "1. Every concept belongs to at least one MOC — required at creation.\n"
        "2. No near-duplicate creation without force=true.\n"
        "3. Every mutation is an individual git commit — every write is revertible.\n"
        "4. Every note has valid required frontmatter (type, title, description, tags).\n"
        "5. Only standard Markdown links in the graph — no WikiLinks.\n"
        "6. type:source notes are immutable after creation — enrich rejects them.\n"
        "\n"
        "Source/concept relationship:\n"
        "- When the user pastes expert material, create a type:source note holding "
        "the raw material, then create type:concept notes that distill the ideas "
        "and link back to the source via the source field or a ## Sources section.\n"
        "- Sources own the raw evidence; concepts are distillations.  Later "
        "evaluation sessions argue against the expert's actual words, not a summary.\n"
        "\n"
        "Required call sequences:\n"
        "- query_knowledge before create_concept — the dedup check backstops this, "
        "but query first to avoid wasted calls.\n"
        "- read_concept before enrich_concept — searching is not reading.\n"
        "- MOC must exist before wiring a concept into it — create the MOC explicitly "
        "first if it doesn't exist; no silent taxonomy growth.\n"
        "\n"
        "Common failure modes:\n"
        "- Dedup rejection: the error lists matching slugs — enrich one of them or "
        "pass force=true if this is genuinely distinct.\n"
        "- Missing MOC: the error says which MOC is missing — create it first.\n"
        "- Source immutability: enrich_concept rejects type:source targets — source "
        "notes are evidence, never rewritten.\n"
        "- Missing note: read_concept on a nonexistent slug errors — check the slug "
        "or query first."
    ),
)

# Resolved vault path — set by ``_resolve_vault`` before tools are called.
_vault: Path | None = None


def _get_vault() -> Path:
    """Return the resolved vault path.  Raises if not configured."""
    if _vault is None:
        raise RuntimeError(
            "Vault path not configured.  Pass --vault <path> or set "
            "LIBRARIAN_VAULT environment variable."
        )
    return _vault


# ─── Tool definitions ────────────────────────────────────────────────────────


@mcp.tool
def get_vault_seed() -> str:
    """Injected at session start.  Returns a bounded map of the vault:
    every MOC (name + description + member count) and the N most recently
    modified concepts.  Hard cap ~40 lines regardless of vault size.

    Use this to orient before querying or creating notes.
    """
    return _get_vault_seed(_get_vault())


@mcp.tool
def query_knowledge(
    query: str,
    type: str | None = None,
    tags: list[str] | None = None,
) -> list[dict[str, str]]:
    """Hybrid semantic + lexical search over the vault.  Free-text relevance uses
    local embeddings with a lexical boost; type and tags remain exact filters.
    Returns matched slugs with title, description, and a snippet.

    ALWAYS call this before create_concept — the server enforces a hard dedup
    check, but querying first avoids wasted round-trips on near-duplicates.

    Args:
        query: Search string (case-insensitive substring match).
        type: Optional note type filter (e.g. "concept", "source").
        tags: Optional list of tags — matches if note has ANY of them.
    """
    return _query_knowledge(_get_vault(), query, type=type, tags=tags)


@mcp.tool
def read_concept(slug: str) -> str:
    """Read a note from the vault.  Returns the complete raw note string
    (frontmatter + body), exactly as stored on disk.

    ALWAYS call this before enrich_concept — searching is not reading.
    You need the current state to know where to append and avoid duplication.

    Args:
        slug: The note's canonical slug (will be normalized).
    """
    return _read_concept(_get_vault(), slug)


@mcp.tool
def create_concept(
    slug: str,
    type: str,
    title: str,
    description: str,
    tags: list[str],
    moc: str,
    body: str = "",
    source: str | None = None,
    force: bool = False,
) -> str:
    """Create a new OKF note in the vault.  Enforces:
      1. Hard dedup check (lexical similarity) — rejected with matching slugs
         listed unless force=true.
      2. Required MOC: ``moc`` must name an existing MOC note.  Bidirectional
         wiring: new note AND MOC updated in one atomic git commit.
      3. Slug normalization, frontmatter validation, timestamp stamping.
      4. Auto-commit with message ``create: <slug>``.

    MOCs themselves are created with type="moc" (a root MOC or a parent MOC
    serves as their ``moc`` anchor; the single root MOC is created at vault
    init and is the one note exempt from the MOC-membership requirement).

    Prerequisites:
    - query_knowledge first to check for near-duplicates.
    - The MOC named in ``moc`` must already exist — if it doesn't, create the
      MOC first (anchored to root or another existing MOC), then create this
      concept.  No silent taxonomy growth.

    For source material: create a type:source note with the raw text, then
    create type:concept notes that link back via the ``source`` field or a
    ``## Sources`` section.  Sources are immutable evidence; concepts are
    distillations.

    Failure modes:
    - Dedup rejection lists matching slugs — enrich one of them or pass
      force=true if this is genuinely a new concept.
    - Missing MOC error names the missing slug — create that MOC first.

    Args:
        slug: Canonical slug (normalized to lowercase kebab-case ASCII).
        type: Note type — one of: moc, concept, source, synthesis.
        title: Human-readable title.
        description: One-sentence summary used by search and the vault seed.
        tags: Non-empty list of tags.
        moc: Slug of an existing MOC note this concept belongs to.
        body: Optional markdown body content.
        source: Optional slug of a source note or bare URL.
        force: If true, bypasses near-duplicate similarity check.
    """
    norm = _create_concept(
        vault=_get_vault(),
        slug=slug,
        type=type,
        title=title,
        description=description,
        tags=tags,
        moc=moc,
        body=body,
        source=source,
        force=force,
    )
    return f"Created note '{norm}' and wired into MOC '{normalize_slug(moc)}'."


@mcp.tool
def enrich_concept(
    slug: str,
    section: str,
    content: str,
) -> str:
    """Append content under a section heading in an existing note.

    Enforces:
      - Rejects ``type: source`` targets — source notes are immutable
        evidence; agents never rewrite the expert's words.
      - Section-targeted append: creates heading if absent, never rewrites
        existing content.
      - Updates ``updated`` timestamp (server clock only).
      - Auto-commits with message ``enrich: <slug> <section>``.

    Prerequisite: call read_concept first — searching is not reading.
    You need the current body to know what's already there.

    Failure modes:
    - Source immutability: rejects type:source targets — use read_concept
      to quote from the source, then enrich the concept instead.
    - Missing note: slug doesn't exist — check the slug or query first.

    Args:
        slug: The note's canonical slug.
        section: Section heading name (without ## prefix).
        content: Content to append under the section.
    """
    norm = _enrich_concept(
        vault=_get_vault(),
        slug=slug,
        section=section,
        content=content,
    )
    return f"Enriched note '{norm}' under section '{section}'."


@mcp.tool
def lint_graph() -> list[dict[str, str]]:
    """Report-only vault lint.  Returns structured findings for:
      - Broken links (target slug doesn't exist)
      - Orphans (concept not reachable from any MOC)
      - Malformed or missing required frontmatter
      - WikiLink syntax occurrences
      - Slug-format violations (from hand-created files)

    Never modifies files or creates git commits.
    The agent repairs findings using the existing write tools:
    - Broken links → update the referencing note's body with enrich_concept.
    - Orphans → wire the concept into an MOC with enrich_concept.
    - WikiLinks → replace with standard [Title](slug.md) links.
    """
    findings = _lint_graph(_get_vault())
    return [asdict(f) for f in findings]


# ─── Vault resolution ────────────────────────────────────────────────────────


def _resolve_vault(argv: list[str] | None = None) -> Path:
    """Resolve vault path from CLI args or env var.

    Priority: ``--vault`` CLI arg > ``LIBRARIAN_VAULT`` env var.

    Returns the resolved Path.

    Raises:
        SystemExit if neither source is provided.
    """
    parser = argparse.ArgumentParser(
        prog="librarian",
        description="Librarian MCP Server — semantic access layer for a personal knowledge vault",
    )
    parser.add_argument(
        "--vault",
        type=str,
        default=None,
        help="Path to the vault directory (or set LIBRARIAN_VAULT env var)",
    )
    args = parser.parse_args(argv)

    vault_str = args.vault or os.environ.get("LIBRARIAN_VAULT")
    if not vault_str:
        parser.error(
            "No vault path provided.  Use --vault <path> or set "
            "LIBRARIAN_VAULT environment variable."
        )

    return Path(vault_str).expanduser().resolve()


# ─── Entry point ─────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> None:
    """Resolve vault, initialize, and run the MCP server on stdio."""
    global _vault
    _vault = _resolve_vault(argv)
    init_vault(_vault)
    mcp.run(transport="stdio")


# ─── CLI entry ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    main()

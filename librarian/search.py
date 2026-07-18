"""Hybrid semantic+lexical search and vault seed.

query_knowledge: hybrid search (fastembed cosine + lexical field boost).
get_vault_seed: bounded ~40-line vault overview (MOCs + recent notes).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np

from librarian.linkgraph import parse_member_links
from librarian.vault import NOTES_DIR, list_notes, parse_frontmatter


# ─── Constants ────────────────────────────────────────────────────────────────

SEED_HARD_CAP = 40  # maximum output lines for get_vault_seed


# ─── Snippet extraction ──────────────────────────────────────────────────────

def _extract_snippet(text: str, query: str, context_chars: int = 120) -> str:
    """Extract a snippet from *text* around the first occurrence of *query*.

    Returns up to *context_chars* characters centred on the match.
    Falls back to the first *context_chars* characters if no match.
    Returns empty string if *text* is empty.
    """
    if not text:
        return ""

    lower_text = text.lower()
    lower_query = query.lower()
    pos = lower_text.find(lower_query)

    if pos == -1:
        # No match — return start of text
        snippet = text[:context_chars]
    else:
        # Centre the window on the match
        start = max(0, pos - context_chars // 2)
        end = min(len(text), pos + len(query) + context_chars // 2)
        snippet = text[start:end]

    # Clean up: collapse whitespace, strip
    snippet = re.sub(r"\s+", " ", snippet).strip()
    if len(snippet) > context_chars:
        snippet = snippet[:context_chars].rsplit(" ", 1)[0] + "…"

    return snippet


def _body_text(body: str) -> str:
    """Strip markdown headings and link syntax for plain-text search."""
    # Remove markdown heading markers
    text = re.sub(r"^#{1,6}\s+", "", body, flags=re.MULTILINE)
    # Remove markdown link syntax: [text](url) → text
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    # Remove list markers
    text = re.sub(r"^[\s]*[-*+]\s+", "", text, flags=re.MULTILINE)
    return text


def _cosine_similarity(a: "np.ndarray", b: "np.ndarray") -> float:
    """Cosine similarity between two float vectors."""
    norm_a = float(np.linalg.norm(a))
    norm_b = float(np.linalg.norm(b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return float(np.dot(a, b) / (norm_a * norm_b))


# ─── Lexical field-match score ────────────────────────────────────────────────

_LEXICAL_BOOST_WEIGHT = 0.15  # additive boost per field match (hybrid signal)
# Absolute floor applied ONLY to pure-semantic queries (no keyword hit anywhere).
# Calibrated to bge-small-en-v1.5: for DISTINCT unrelated notes, cosine tops out
# ~0.61, while a genuine paraphrase match lands ~0.75 — so 0.65 sits in that gap.
# (Near-DUPLICATE content overlaps this band; that case is handled by the
# lexical-bar branch, not this floor.) Do not lower without re-measuring.
_MIN_RELEVANCE = 0.65


def _lexical_field_score(
    query_lower: str,
    slug: str,
    fm: dict[str, Any],
    body_lower: str,
) -> int:
    """Count how many fields match the query (substring, case-insensitive).

    Fields checked: slug, title, description, tags, body.
    Returns the raw count (0–5); the caller multiplies by ``_LEXICAL_BOOST_WEIGHT``.
    """
    score = 0
    if query_lower in slug.lower():
        score += 1
    title = str(fm.get("title", ""))
    if query_lower in title.lower():
        score += 1
    description = str(fm.get("description", ""))
    if query_lower in description.lower():
        score += 1
    note_tags = fm.get("tags", [])
    if isinstance(note_tags, list):
        for tag in note_tags:
            if query_lower in str(tag).lower():
                score += 1
                break
    if body_lower and query_lower in body_lower:
        score += 1
    return score


# ─── query_knowledge ─────────────────────────────────────────────────────────


def query_knowledge(
    vault: Path,
    query: str,
    *,
    type: str | None = None,
    tags: list[str] | None = None,
) -> list[dict[str, str]]:
    """Hybrid semantic + lexical search over the vault.

    Expected ``librarian.embed`` API (two functions):

    * ``embed_text(text: str) -> NDArray[float32]``
      Returns a dense vector for the given text.
    * ``ensure_indexed(vault: Path) -> dict[str, {hash: str, vector: list[float]}]``
      Lazily builds / refreshes the sidecar embedding index.  Returns a dict
      mapping slug → index entry.  Each entry has at least ``"hash"`` (content
      hash for staleness) and ``"vector"`` (list of floats, JSON-safe).

    Ranking:
      1. ``type`` / ``tags`` filters applied first (exact-match, lexical).
      2. Semantic score = cosine(query_vec, note_vec) over the filtered set.
      3. Hybrid = cosine + small lexical boost per exact slug / title / tag /
         description / body field hit (so exact-name lookups still rank top).
      4. Deterministic sort: score descending, slug ascending.

    Returns a list of ``{slug, title, description, snippet}`` dicts.
    """
    if not query or not isinstance(query, str):
        return []

    # Lazy import so the module loads even if embed/fastembed is absent.
    from librarian.embed import embed_text, ensure_indexed

    query_lower = query.lower()
    all_notes = list_notes(vault)  # [(slug, frontmatter), ...]

    # ── Pass 1: structural filters (type + tags) ────────────────────────
    candidates: list[tuple[str, dict[str, Any]]] = []
    for slug, fm in all_notes:
        if type is not None and fm.get("type") != type:
            continue
        if tags:
            note_tags = fm.get("tags", [])
            if not isinstance(note_tags, list):
                note_tags = []
            if not set(tags) & set(note_tags):
                continue
        candidates.append((slug, fm))

    if not candidates:
        return []

    # ── Pass 2: semantic + lexical scoring ──────────────────────────────
    # Ensure the sidecar index is up-to-date (lazy build / refresh).
    # Returns {slug: {hash, vector}}.
    index = ensure_indexed(vault)

    # Embed the query once.
    query_vec = embed_text(query)

    # Score every candidate (no gating yet).
    scored: list[tuple[float, float, int, str, str, str, str]] = []  # (hybrid, cosine, lex, slug, title, desc, snippet)

    for slug, fm in candidates:
        # Semantic score: cosine(query_vec, note_vec)
        index_entry = index.get(slug)
        if index_entry is not None and "vector" in index_entry:
            note_vec = np.asarray(index_entry["vector"], dtype=np.float32)
            cosine = _cosine_similarity(query_vec, note_vec)
        else:
            cosine = 0.0

        # Lexical field-match count (slug, title, description, tags, body)
        note_path = vault / NOTES_DIR / f"{slug}.md"
        body = ""
        try:
            raw = note_path.read_text(encoding="utf-8")
            _, body = parse_frontmatter(raw)
        except Exception:
            pass

        body_plain = _body_text(body) if body else ""
        body_lower = body_plain.lower() if body_plain else ""
        lex_score = _lexical_field_score(query_lower, slug, fm, body_lower)

        hybrid_score = cosine + lex_score * _LEXICAL_BOOST_WEIGHT

        title = str(fm.get("title", ""))
        description = str(fm.get("description", ""))

        # Snippet: prefer body match, fall back to description, then body start.
        snippet: str
        if body_plain and query_lower in body_lower:
            snippet = _extract_snippet(body_plain, query)
        elif query_lower in description.lower():
            snippet = _extract_snippet(description, query)
        elif body_plain:
            snippet = _extract_snippet(body_plain, query)
        else:
            snippet = description

        scored.append((hybrid_score, cosine, lex_score, slug, title, description, snippet))

    # ── Pass 3: two-mode admission + deterministic sort ─────────────────
    # bge-small-en-v1.5 cannot separate near-duplicate noise from genuine
    # matches with an absolute cosine floor: measured, near-duplicate notes
    # land ~0.70-0.755 while a true paraphrase match lands ~0.76 — the bands
    # overlap.  The only reliable separator when a keyword is present is the
    # lexical hit itself, so admission is query-adaptive:
    lexical_cosines = [c for _, c, lex, *_ in scored if lex > 0]
    if lexical_cosines:
        # Keyword query: keep every lexical hit, plus any semantic-only note
        # at least as cosine-relevant as the weakest keyword hit.  The bar is
        # derived from the query's own matches, not a fixed constant, so
        # near-duplicate noise (below the keyword hit) is excluded while a
        # genuinely-strong paraphrase match still surfaces.
        bar = min(lexical_cosines)
        filtered = [
            (h, s, t, d, sn)
            for h, c, lex, s, t, d, sn in scored
            if lex > 0 or c >= bar
        ]
    else:
        # Pure semantic query (no keyword hits anywhere): absolute floor,
        # calibrated to the model's distinct-unrelated noise band.
        filtered = [
            (h, s, t, d, sn)
            for h, c, lex, s, t, d, sn in scored
            if h >= _MIN_RELEVANCE
        ]

    # Score descending, slug ascending for ties.
    # Quantise to 2 dp so semantically-equivalent notes fall back to slug.
    filtered.sort(key=lambda x: (-round(x[0], 2), x[1]))

    return [
        {"slug": s, "title": t, "description": d, "snippet": sn}
        for _, s, t, d, sn in filtered
    ]


# ─── get_vault_seed ──────────────────────────────────────────────────────────

def get_vault_seed(vault: Path) -> str:
    """Return a bounded overview of the vault (~40 lines max).

    Format:
      - Section: "## MOCs" — one line per MOC: "name — description (N members)"
      - Section: "## Recent Notes" — one line per note: "name — description"
      - Hard cap: never exceeds SEED_HARD_CAP lines total.

    Every MOC is included (with name, description, member count).
    Recent non-MOC notes are included most-recently-modified first.
    If the total would exceed the cap, recent notes are truncated.
    Full member lists are never shown.
    """
    all_notes = list_notes(vault)

    # Separate MOCs and non-MOCs
    mocs: list[tuple[str, dict[str, Any], int]] = []  # (slug, fm, member_count)
    non_mocs: list[tuple[str, dict[str, Any]]] = []

    for slug, fm in all_notes:
        if not fm:
            continue
        note_type = fm.get("type")
        if note_type == "moc":
            # Count members
            note_path = vault / NOTES_DIR / f"{slug}.md"
            member_count = 0
            try:
                raw = note_path.read_text(encoding="utf-8")
                _, body = parse_frontmatter(raw)
                member_count = len(parse_member_links(body))
            except Exception:
                pass
            mocs.append((slug, fm, member_count))
        else:
            non_mocs.append((slug, fm))

    # Sort MOCs alphabetically by slug for determinism
    mocs.sort(key=lambda x: x[0])

    # Sort non-MOCs by updated timestamp (most recent first), then slug
    def _sort_key(item: tuple[str, dict[str, Any]]) -> tuple[str, str]:
        slug, fm = item
        return (str(fm.get("updated", "")), slug)

    non_mocs.sort(key=_sort_key, reverse=True)

    # Build output lines
    lines: list[str] = []

    # Header + MOCs section
    lines.append("## MOCs")
    for slug, fm, count in mocs:
        name = fm.get("title", slug)
        desc = fm.get("description", "")
        lines.append(f"{name} — {desc} ({count} members)")

    # Recent notes section
    lines.append("")
    lines.append("## Recent Notes")

    # How many recent notes can we fit?
    used_lines = len(lines)
    remaining = SEED_HARD_CAP - used_lines
    # We need at least 1 line per note; if cap is hit, trim
    recent_to_show = max(0, min(len(non_mocs), remaining))

    for slug, fm in non_mocs[:recent_to_show]:
        name = fm.get("title", slug)
        desc = fm.get("description", "")
        lines.append(f"{name} — {desc}")

    # Hard cap enforcement: trim if somehow exceeded
    if len(lines) > SEED_HARD_CAP:
        lines = lines[:SEED_HARD_CAP]

    return "\n".join(lines)

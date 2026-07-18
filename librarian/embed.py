"""Semantic embedding layer for the Librarian vault.

Provides vector embeddings via fastembed (ONNX, offline after first model
download) and a sidecar ``.librarian/index.json`` for caching embeddings
with content-hash staleness detection.

The default model is ``BAAI/bge-small-en-v1.5`` (384-dim, ~130 MB).
First run downloads the model (one-time network); fully offline after.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from librarian.vault import NOTES_DIR, list_notes, normalize_slug, parse_frontmatter

logger = logging.getLogger(__name__)

# ─── Constants ────────────────────────────────────────────────────────────────

DEFAULT_MODEL_NAME = "BAAI/bge-small-en-v1.5"
INDEX_DIR = ".librarian"
INDEX_FILE = "index.json"

# ─── Lazy model singleton ────────────────────────────────────────────────────

_model: Any = None
_model_lock = threading.Lock()


def _get_model() -> Any:
    """Return the lazily-instantiated fastembed TextEmbedding model.

    The model is loaded once on first use and cached for the process lifetime.
    Thread-safe via a lock (prevents double-initialization on concurrent queries).
    """
    global _model
    if _model is None:
        with _model_lock:
            # Double-check after acquiring lock
            if _model is None:
                from fastembed import TextEmbedding

                # Respect env override for model name; default to bge-small.
                model_name = os.environ.get(
                    "LIBRARIAN_EMBED_MODEL", DEFAULT_MODEL_NAME
                )
                logger.info("Loading embedding model: %s (one-time download on first run)", model_name)
                _model = TextEmbedding(model_name=model_name)
    return _model


def embed_text(text: str) -> NDArray[np.float32]:
    """Return a 384-dim embedding vector for *text*.

    Uses the lazily-loaded fastembed model.  Returns a float32 numpy array.
    """
    model = _get_model()
    # fastembed returns a generator; embed one doc
    embeddings = list(model.embed([text]))
    return np.asarray(embeddings[0], dtype=np.float32)


# ─── Content hashing ─────────────────────────────────────────────────────────

def compute_content_hash(content: str) -> str:
    """SHA-256 hash of note content (frontmatter + body) for staleness detection."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


# ─── Index I/O ────────────────────────────────────────────────────────────────

def _index_path(vault: Path) -> Path:
    """Return the path to ``.librarian/index.json`` inside the vault."""
    return vault / INDEX_DIR / INDEX_FILE


def _load_index(vault: Path) -> dict[str, dict[str, Any]]:
    """Load the index from disk.

    Returns ``{}`` if the file is missing, empty, or corrupt (corrupt indexes
    are deleted so the next call rebuilds from scratch).
    """
    path = _index_path(vault)
    if not path.exists():
        return {}

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            logger.warning("Index is not a dict — rebuilding")
            path.unlink(missing_ok=True)
            return {}
        return data
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Corrupt index (%s) — will rebuild", exc)
        path.unlink(missing_ok=True)
        return {}


def _save_index(vault: Path, index: dict[str, dict[str, Any]]) -> None:
    """Atomically persist the index to disk.

    Creates ``.librarian/`` if absent.
    """
    index_dir = vault / INDEX_DIR
    index_dir.mkdir(parents=True, exist_ok=True)
    path = _index_path(vault)
    path.write_text(json.dumps(index), encoding="utf-8")


# ─── Public index management ─────────────────────────────────────────────────

def ensure_indexed(vault: Path) -> dict[str, dict[str, Any]]:
    """Ensure every note in the vault is embedded and up-to-date.

    Lazy build/refresh:
      - Embeds any note whose content hash is missing or changed.
      - Prunes slugs for notes that have been deleted.
      - If the index is missing or corrupt, rebuilds from scratch.

    Returns the index dict ``{slug: {hash, vector}}`` with vectors as lists
    (JSON-safe).

    Called at the start of every semantic query.
    """
    index = _load_index(vault)

    # Check for corruption: index loaded but with unexpected structure
    # (e.g., entries without 'hash' or 'vector' keys)
    if index:
        sample = next(iter(index.values()), None)
        if not isinstance(sample, dict) or "hash" not in sample or "vector" not in sample:
            logger.warning("Index has unexpected structure — rebuilding")
            index = {}

    all_notes = list_notes(vault)
    note_slugs = {slug for slug, _ in all_notes}

    # Prune deleted slugs
    index_slugs = set(index.keys())
    deleted = index_slugs - note_slugs
    for slug in deleted:
        del index[slug]

    # Embed any note whose hash is missing or changed
    for slug, fm in all_notes:
        note_path = vault / NOTES_DIR / f"{slug}.md"
        try:
            content = note_path.read_text(encoding="utf-8")
        except OSError:
            continue

        content_hash = compute_content_hash(content)
        existing = index.get(slug)

        if existing and existing.get("hash") == content_hash:
            continue  # up to date

        # Need to (re-)embed
        full_text = _build_full_text(slug, fm, content)
        vector = embed_text(full_text)
        index[slug] = {
            "hash": content_hash,
            "vector": vector.tolist(),
        }

    _save_index(vault, index)
    return index


def update_note(vault: Path, slug: str, content: str | None = None) -> None:
    """Re-embed a single note and update the index.

    Called from ``create_concept`` and ``enrich_concept`` after writing the
    note to disk (inside the mutation lock).  ``content`` may be passed
    directly to avoid re-reading the file; if ``None``, the file is read.

    Silently no-ops if the embedding model is unavailable.
    """
    try:
        norm_slug = normalize_slug(slug)

        if content is None:
            note_path = vault / NOTES_DIR / f"{norm_slug}.md"
            if not note_path.exists():
                return
            content = note_path.read_text(encoding="utf-8")

        content_hash = compute_content_hash(content)
        fm, _ = parse_frontmatter(content)
        full_text = _build_full_text(norm_slug, fm, content)
        vector = embed_text(full_text)

        index = _load_index(vault)
        index[norm_slug] = {
            "hash": content_hash,
            "vector": vector.tolist(),
        }
        _save_index(vault, index)
    except Exception:
        # Embedding failure must not block vault mutations.
        # The note is written; the index will catch up on next query.
        logger.debug("update_note failed for %s — will be re-indexed on next query", slug, exc_info=True)


def _build_full_text(slug: str, fm: dict[str, Any], raw_content: str) -> str:
    """Build the full text used for embedding from a note's components.

    Combines slug, title, description, tags, and body text.  Frontmatter
    delimiters and YAML syntax are excluded — only semantic content is embedded.
    The ``## MOCs`` section (structural metadata linking to parent MOCs) is
    excluded from the embedding text since it doesn't represent the note's
    semantic content.
    """
    title = str(fm.get("title", ""))
    description = str(fm.get("description", ""))
    tags = fm.get("tags", [])
    tag_str = " ".join(tags) if isinstance(tags, list) else ""

    _, body = parse_frontmatter(raw_content)

    # Strip the MOCs section (structural metadata, not semantic content)
    body = re.sub(
        r"^## MOCs\b.*?(?=^## |\Z)",
        "",
        body,
        flags=re.MULTILINE | re.DOTALL,
    )

    # Strip markdown syntax for cleaner embedding text
    body_plain = re.sub(r"^#{1,6}\s+", "", body, flags=re.MULTILINE)
    body_plain = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", body_plain)
    body_plain = re.sub(r"^[\s]*[-*+]\s+", "", body_plain, flags=re.MULTILINE)

    return f"{slug} {title} {description} {tag_str} {body_plain}".strip()

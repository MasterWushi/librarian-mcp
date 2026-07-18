"""Vault filesystem primitives: slugs, frontmatter, git, init.

Slice 1 — foundational layer.  All higher-level tools (server.py) depend on this.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from librarian.linkgraph import append_member_link, append_under_section

# ─── Constants ────────────────────────────────────────────────────────────────

NOTES_DIR = "notes"
INDEX_DIR = ".librarian"  # sidecar directory for derived embedding index
ROOT_SLUG = "root"
ROOT_TITLE = "Root"
ROOT_DESCRIPTION = "Root map of content for the vault."

VALID_TYPES = {"moc", "concept", "source", "synthesis"}
REQUIRED_FM_FIELDS = {"type", "title", "description", "tags", "created", "updated"}

# Process-wide lock serializing all vault mutations (create, enrich).
# Prevents read-modify-write races on shared MOC files when multiple
# tool calls arrive in the same server process.  The server is single-process
# (stdio, one client), so a threading.Lock is sufficient — no cross-process
# file locking (fcntl) needed.  Revisit only if multi-process access appears.
_MUTATION_LOCK = threading.Lock()

# Reusable frontmatter dumper that never inserts explicit-document-end markers
# (which some YAML parsers choke on).
_yaml_dumper = yaml.SafeDumper
_yaml_dumper.add_representer(
    type(None),
    lambda dumper, value: dumper.represent_scalar("tag:yaml.org,2002:null", "null"),
)


# ─── Timestamps ───────────────────────────────────────────────────────────────

def utc_now_iso() -> str:
    """Server-clock UTC timestamp in ISO-8601 with trailing Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ─── Slug normalization ──────────────────────────────────────────────────────

def normalize_slug(raw: str) -> str:
    """Canonical slug: lowercase ASCII kebab-case.

    Rules (spec §2 — Identity):
      1. NFKD-unicode-decompose, drop non-ASCII.
      2. Lowercase.
      3. Replace runs of non-alphanumeric chars (spaces, underscores, existing
         hyphens, punctuation) with a single hyphen.
      4. Strip leading/trailing hyphens.
      5. Empty result is an error.

    >>> normalize_slug("Reinforcement Learning!")
    'reinforcement-learning'
    >>> normalize_slug("  OOP  Patterns  ")
    'oop-patterns'
    """
    # 1. NFKD normalize and drop non-ASCII combining marks
    nfkd = unicodedata.normalize("NFKD", raw)
    ascii_only = nfkd.encode("ascii", "ignore").decode("ascii")

    # 2. Lowercase
    lowered = ascii_only.lower()

    # 3. Replace non-alphanumeric runs with hyphen
    slugified = re.sub(r"[^a-z0-9]+", "-", lowered)

    # 4. Strip leading/trailing hyphens
    slug = slugified.strip("-")

    if not slug:
        raise ValueError(f"Slug is empty after normalizing {raw!r}")
    return slug


# ─── Frontmatter helpers ─────────────────────────────────────────────────────

def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split a note into (frontmatter_dict, body).

    Assumes YAML frontmatter delimited by '---' on its own line at file start.
    Returns ({}, original_text) if no frontmatter block is found.
    """
    if not text.startswith("---"):
        return {}, text

    # Find the closing '---'
    try:
        end = text.index("---", 3)
    except ValueError:
        return {}, text  # malformed — treat as no frontmatter

    yaml_block = text[3:end]
    body = text[end + 3:]
    if body.startswith("\n"):
        body = body[1:]  # drop the newline after closing ---

    fm = yaml.safe_load(yaml_block) or {}
    return fm, body


def serialize_frontmatter(fm: dict[str, Any], body: str) -> str:
    """Compose a note string: YAML frontmatter + body."""
    yaml_str = yaml.dump(fm, Dumper=_yaml_dumper, default_flow_style=False, allow_unicode=True)
    return f"---\n{yaml_str}---\n{body}"


def validate_frontmatter(
    fm: dict[str, Any],
    *,
    require_all: bool = True,
) -> list[str]:
    """Validate frontmatter against the required schema.

    Returns a list of human-readable error strings; empty list means valid.

    If *require_all* is False (used when reading existing notes), missing
    fields are tolerated — only present-field values are validated.
    """
    errors: list[str] = []

    note_type = fm.get("type")
    if note_type is not None and note_type not in VALID_TYPES:
        errors.append(f"type must be one of {VALID_TYPES}, got {note_type!r}")

    if require_all:
        for field in REQUIRED_FM_FIELDS:
            if field not in fm:
                errors.append(f"required field missing: {field}")

    if "title" in fm and not isinstance(fm["title"], str):
        errors.append(f"title must be a string, got {type(fm['title']).__name__}")

    if "description" in fm and not isinstance(fm["description"], str):
        errors.append(f"description must be a string, got {type(fm['description']).__name__}")

    if "tags" in fm and not isinstance(fm["tags"], list):
        errors.append(f"tags must be a list, got {type(fm['tags']).__name__}")

    for ts_field in ("created", "updated"):
        if ts_field in fm:
            if not isinstance(fm[ts_field], str):
                errors.append(f"{ts_field} must be a string, got {type(fm[ts_field]).__name__}")

    return errors


# ─── Git helpers ──────────────────────────────────────────────────────────────

def _git(vault: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run a git command in the vault directory."""
    return subprocess.run(
        ["git", *args],
        cwd=vault,
        capture_output=True,
        text=True,
        check=check,
    )


def auto_commit(vault: Path, message: str) -> str:
    """Stage all changes and commit.

    Returns the short hash on success.
    Raises RuntimeError with an instructive message on failure.
    """
    # Stage everything in the vault tree
    _git(vault, "add", "-A")

    # Commit — allow empty in case of idempotent writes
    result = _git(vault, "commit", "-m", message, "--allow-empty", check=False)

    if result.returncode != 0:
        raise RuntimeError(
            f"Git commit failed (exit {result.returncode}). "
            f"stdout: {result.stdout.strip()} | stderr: {result.stderr.strip()}"
        )

    # Extract short hash
    rev = _git(vault, "rev-parse", "--short", "HEAD")
    return rev.stdout.strip()


# ─── Vault initialization ────────────────────────────────────────────────────

def init_vault(vault: Path) -> None:
    """Ensure the vault exists and is ready: git repo, notes dir, root MOC.

    Idempotent — safe to call on every server start (spec §1 / AGENTS.md).
    """
    # Ensure the vault directory itself exists
    vault.mkdir(parents=True, exist_ok=True)

    # Git init
    if not (vault / ".git").exists():
        _git(vault, "init")
        # Ensure commits work even if global git user is not configured
        _git(vault, "config", "user.email", "librarian@local")
        _git(vault, "config", "user.name", "Librarian")

    # Notes directory
    notes = vault / NOTES_DIR
    notes.mkdir(parents=True, exist_ok=True)

    # .gitignore — exclude derived embedding index from vault git
    gitignore = vault / ".gitignore"
    existing = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
    if INDEX_DIR not in existing:
        lines = existing.rstrip("\n")
        if lines:
            lines += "\n"
        lines += INDEX_DIR + "/\n"
        gitignore.write_text(lines, encoding="utf-8")

    # Root MOC — the only note exempt from MOC-membership requirement
    root_path = notes / f"{ROOT_SLUG}.md"
    if not root_path.exists():
        now = utc_now_iso()
        root_fm: dict[str, Any] = {
            "type": "moc",
            "title": ROOT_TITLE,
            "description": ROOT_DESCRIPTION,
            "tags": ["root", "moc"],
            "created": now,
            "updated": now,
        }
        root_path.write_text(serialize_frontmatter(root_fm, ""), encoding="utf-8")

        # Initial commit so git has at least one commit
        auto_commit(vault, f"create: {ROOT_SLUG}")


# ─── Note listing ────────────────────────────────────────────────────────────

def _note_path(vault: Path, slug: str) -> Path:
    """Return the file path for a note with the given slug."""
    return vault / NOTES_DIR / f"{slug}.md"


def list_notes(vault: Path) -> list[tuple[str, dict[str, Any]]]:
    """List all note slugs with their frontmatter.

    Returns a list of (slug, frontmatter_dict) tuples.
    Skips files that can't be parsed.
    """
    notes_dir = vault / NOTES_DIR
    if not notes_dir.exists():
        return []

    result: list[tuple[str, dict[str, Any]]] = []
    for p in notes_dir.glob("*.md"):
        slug = p.stem
        try:
            text = p.read_text(encoding="utf-8")
            fm, _ = parse_frontmatter(text)
            result.append((slug, fm))
        except Exception:
            continue  # skip unreadable files
    return result


# ─── Near-duplicate detection ────────────────────────────────────────────────

def _levenshtein_distance(s: str, t: str) -> int:
    """Standard Levenshtein edit distance (DP)."""
    m, n = len(s), len(t)
    # Optimize: use two rows instead of full matrix
    if m < n:
        return _levenshtein_distance(t, s)
    prev = list(range(n + 1))
    curr = [0] * (n + 1)
    for i in range(1, m + 1):
        curr[0] = i
        for j in range(1, n + 1):
            cost = 0 if s[i - 1] == t[j - 1] else 1
            curr[j] = min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost)
        prev, curr = curr, prev
    return prev[n]


def find_near_duplicates(
    vault: Path,
    slug: str,
    title: str,
    tags: list[str],
) -> list[str]:
    """Check for near-duplicate notes based on slug, title, and tags.

    Returns a list of slugs that look like duplicates.
    Skips the root MOC in comparisons.
    """
    existing = list_notes(vault)
    matches: list[str] = []
    norm_slug = normalize_slug(slug)
    norm_title = title.lower().strip()
    tag_set = set(tags)

    for existing_slug, fm in existing:
        # Skip root MOC — it's always present
        if existing_slug == ROOT_SLUG:
            continue

        if not fm:
            continue

        # --- Slug exact match ---
        if existing_slug == norm_slug:
            matches.append(existing_slug)
            continue

        # --- Title exact match (case-insensitive) ---
        existing_title = str(fm.get("title", "")).lower().strip()
        if existing_title and existing_title == norm_title:
            matches.append(existing_slug)
            continue

        # --- Tag overlap + similar title ---
        existing_tags = fm.get("tags", [])
        if isinstance(existing_tags, list) and existing_tags and tag_set:
            overlap = tag_set & set(existing_tags)
            if overlap and existing_title:
                # Significant tag overlap (>50% of either set) + title similarity
                # Require at least 2 shared tags to avoid false positives on
                # generic single-tag notes (e.g. ["test"]).
                union_size = len(tag_set | set(existing_tags))
                if (len(overlap) >= 2
                    and len(overlap) * 2 > union_size
                    and _levenshtein_distance(norm_title[:20], existing_title[:20]) <= 2):
                    matches.append(existing_slug)
                    continue

        # --- Very similar slug alone ---
        # Scale threshold by slug length to avoid false positives on short
        # slugs like "concept-a" vs "concept-b".
        slug_len = max(len(norm_slug), len(existing_slug))
        slug_dist = _levenshtein_distance(norm_slug, existing_slug)
        if (slug_len >= 12 and slug_dist <= 1) or (slug_len >= 20 and slug_dist <= 2):
            matches.append(existing_slug)
            continue

    return matches


# ─── create_concept ──────────────────────────────────────────────────────────

def create_concept(
    vault: Path,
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
    """Create a new note in the vault.

    Enforces (spec §3 — create_concept / spec §5 invariants):
      1. Slug normalization and required-frontmatter validation.
      2. MOC existence check — ``moc`` must name an existing MOC note.
      3. Hard lexical dedup (slug/title/tags) unless ``force=True``.
      4. Bidirectional wiring: new note links to its MOC, MOC member list
         links back.
      5. Auto-commit with message ``create: <slug>``.

    Returns the normalized slug.

    Raises:
        ValueError on validation failure, missing MOC, or near-duplicate hit.
        RuntimeError on git commit failure.
    """
    # ── 1. Normalize & validate inputs ────────────────────────────────────
    norm_slug = normalize_slug(slug)
    if norm_slug == ROOT_SLUG:
        raise ValueError("Slug 'root' is reserved for the vault root MOC.")

    if type not in VALID_TYPES:
        raise ValueError(f"type must be one of {VALID_TYPES}, got {type!r}")

    if not title or not isinstance(title, str):
        raise ValueError("title is required and must be a non-empty string.")

    if not description or not isinstance(description, str):
        raise ValueError("description is required and must be a non-empty string.")

    if not isinstance(tags, list) or not tags:
        raise ValueError("tags is required and must be a non-empty list.")

    # ── Begin mutation region (locked) ───────────────────────────────────
    # MOC existence check, dedup check, writes, and auto-commit are all
    # inside this lock so that concurrent create_concept calls targeting
    # the same MOC cannot interleave their read-modify-write and clobber
    # member links.
    with _MUTATION_LOCK:

        # ── 2. MOC existence check ────────────────────────────────────────────
        moc = normalize_slug(moc)  # normalize MOC arg consistently
        moc_path = _note_path(vault, moc)
        if not moc_path.exists():
            raise ValueError(
                f"MOC '{moc}' does not exist. Create the MOC explicitly first."
            )

        moc_fm, moc_body = parse_frontmatter(moc_path.read_text(encoding="utf-8"))
        if moc_fm.get("type") != "moc":
            raise ValueError(
                f"Note '{moc}' exists but is not a MOC (type={moc_fm.get('type')!r}). "
                f"Create the MOC explicitly first."
            )

        # ── 3. Hard near-duplicate check ──────────────────────────────────────
        if not force:
            dupes = find_near_duplicates(vault, norm_slug, title, tags)
            if dupes:
                raise ValueError(
                    f"Near-duplicate detected: {dupes}. "
                    f"Enrich one of those notes or pass force=true."
                )
        else:
            # force bypasses similarity but must never overwrite an existing slug
            if _note_path(vault, norm_slug).exists():
                raise ValueError(
                    f"Note '{norm_slug}' already exists. "
                    f"force=true bypasses similarity checks but does not overwrite."
                )

        # ── 4. Build frontmatter and body ─────────────────────────────────────
        now = utc_now_iso()
        fm: dict[str, Any] = {
            "type": type,
            "title": title,
            "description": description,
            "tags": tags,
            "created": now,
            "updated": now,
        }
        if source:
            fm["source"] = source

        # Prepend MOCs section (bidirectional: note → MOC)
        moc_section = f"## MOCs\n\n- [{moc_fm.get('title', moc)}]({moc}.md)\n\n"
        full_body = moc_section + body if body else moc_section

        # ── 5. Write the note ─────────────────────────────────────────────────
        note_content = serialize_frontmatter(fm, full_body)
        note_file = _note_path(vault, norm_slug)
        note_file.write_text(note_content, encoding="utf-8")

        # ── 6. Wire MOC → note (append to MOC member list) ───────────────────
        moc_body = append_member_link(moc_body, title, norm_slug)
        moc_path.write_text(
            serialize_frontmatter(moc_fm, moc_body), encoding="utf-8"
        )

        # ── 7. Update semantic index (derived artifact) ──────────────────────
        try:
            from librarian.embed import update_note

            update_note(vault, norm_slug, content=note_content)
        except ImportError:
            pass  # embed module not available; skip indexing

        # ── 8. Atomic git commit ──────────────────────────────────────────────
        auto_commit(vault, f"create: {norm_slug}")

    # ── End mutation region ──────────────────────────────────────────────
    return norm_slug


# ─── read_concept ────────────────────────────────────────────────────────────

def read_concept(
    vault: Path,
    slug: str,
) -> str:
    """Read a note from the vault.

    Returns the complete raw note string (frontmatter + body), exactly as
    stored on disk.

    Raises:
        ValueError if the note does not exist.
    """
    norm_slug = normalize_slug(slug)
    note_file = _note_path(vault, norm_slug)
    if not note_file.exists():
        raise ValueError(f"Note '{norm_slug}' does not exist.")

    return note_file.read_text(encoding="utf-8")


def _read_concept_parsed(
    vault: Path,
    slug: str,
) -> tuple[dict[str, Any], str]:
    """Internal helper: read a note and return parsed (frontmatter, body).

    Used by enrich_concept which needs structural access to frontmatter
    and body.  Not part of the public API.
    """
    raw = read_concept(vault, slug)
    return parse_frontmatter(raw)


# ─── enrich_concept ──────────────────────────────────────────────────────────

def enrich_concept(
    vault: Path,
    slug: str,
    section: str,
    content: str,
) -> str:
    """Append content under a section heading in an existing note.

    Enforces (spec §3 — enrich_concept):
      1. Note must exist.
      2. Rejects ``type: source`` targets (source notes are immutable).
      3. ``section`` and ``content`` must be non-empty strings.
      4. Content is appended under ``## <section>``, creating the heading
         if absent.  All other text is preserved.
      5. Only the ``updated`` timestamp is changed (server clock).
      6. Auto-commit with message ``enrich: <slug> <section>``.

    Returns the normalized slug.

    Raises:
        ValueError on validation failure, missing note, or source immutability.
        RuntimeError on git commit failure.
    """
    # ── 1. Normalize & validate inputs ────────────────────────────────────
    norm_slug = normalize_slug(slug)

    if not section or not isinstance(section, str):
        raise ValueError("section must be a non-empty string.")

    if not content or not isinstance(content, str):
        raise ValueError("content must be a non-empty string.")

    # ── Begin mutation region (locked) ───────────────────────────────────
    # Existence check, read, source-immutability check, append, timestamp
    # update, write-back, and auto-commit are all inside this lock so that
    # concurrent enrich_concept calls cannot interleave reads and writes
    # to the same note file (stale-read / clobber prevention).
    with _MUTATION_LOCK:

        # ── 2. Existence check & read ─────────────────────────────────────────
        note_file = _note_path(vault, norm_slug)
        if not note_file.exists():
            raise ValueError(f"Note '{norm_slug}' does not exist.")

        fm, body = _read_concept_parsed(vault, norm_slug)

        # ── 3. Source immutability ─────────────────────────────────────────────
        if fm.get("type") == "source":
            raise ValueError(
                f"Note '{norm_slug}' has type: source and is immutable. "
                f"Source notes cannot be enriched."
            )

        # ── 4. Append under section ───────────────────────────────────────────
        body = append_under_section(body, section, content)

        # ── 5. Update timestamp (server clock only) ───────────────────────────
        fm["updated"] = utc_now_iso()

        # ── 6. Write back ─────────────────────────────────────────────────────
        updated_content = serialize_frontmatter(fm, body)
        note_file.write_text(updated_content, encoding="utf-8")

        # ── 7. Update semantic index (derived artifact) ──────────────────────
        try:
            from librarian.embed import update_note

            update_note(vault, norm_slug, content=updated_content)
        except ImportError:
            pass  # embed module not available; skip indexing

        # ── 8. Atomic git commit ──────────────────────────────────────────────
        auto_commit(vault, f"enrich: {norm_slug} {section}")

    # ── End mutation region ──────────────────────────────────────────────
    return norm_slug

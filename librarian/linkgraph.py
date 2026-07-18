"""Link-graph utilities: MOC member list management and vault lint.

Handles the bidirectional wiring between MOCs and their member notes.
The MOC's body contains a ``## Members`` section with markdown links to each
member.  ``append_member_link`` adds a link there; ``parse_member_links``
reads them back.

``lint_graph`` performs report-only structural analysis of the vault:
broken links, orphan concepts, malformed frontmatter, WikiLink occurrences,
and slug-format violations.  Never modifies files or creates git commits.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

# Matches ``- [Title](slug.md)`` lines inside a ``## Members`` section.
_MEMBER_LINK_RE = re.compile(r"^\s*-\s+\[.+?\]\(([^)]+\.md)\)\s*$")

# Matches any markdown link to a .md file: [text](something.md)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]*\.md)\)")

# Matches Obsidian WikiLink syntax: [[...]]
_WIKILINK_RE = re.compile(r"\[\[[^\]]*\]\]")

# Required frontmatter fields per spec §2.
_REQUIRED_FM_FIELDS = ("type", "title", "description", "tags", "created", "updated")

# Valid note types per spec §2.
_VALID_TYPES = {"moc", "concept", "source", "synthesis"}

# Finding categories.
CATEGORY_BROKEN_LINK = "broken_link"
CATEGORY_ORPHAN = "orphan"
CATEGORY_FRONTMATTER = "frontmatter"
CATEGORY_WIKILINK = "wikilink"
CATEGORY_SLUG_FORMAT = "slug_format"


@dataclass(frozen=True, slots=True)
class Finding:
    """A single lint finding.  Frozen and slotted for deterministic iteration.

    Serialized via ``asdict()`` for future FastMCP tool responses.
    """
    category: str
    severity: str       # "error" or "warning"
    slug: str
    message: str


def parse_member_links(body: str) -> list[str]:
    """Return slugs of members listed under ``## Members`` in *body*.

    Only considers lines after the ``## Members`` heading until the next
    heading of equal or higher level (``##`` or ``#``) or end-of-string.
    """
    # Find the ## Members heading
    heading_match = re.search(r"^## Members\s*$", body, re.MULTILINE)
    if not heading_match:
        return []

    # Everything after the heading
    after = body[heading_match.end():]

    # Stop at next ## or # heading
    next_heading = re.search(r"^#{1,2}\s+", after, re.MULTILINE)
    if next_heading:
        section = after[: next_heading.start()]
    else:
        section = after

    slugs: list[str] = []
    for line in section.splitlines():
        m = _MEMBER_LINK_RE.match(line)
        if m:
            # Extract slug from "slug.md"
            slug_file = m.group(1)
            slugs.append(slug_file.removesuffix(".md"))
    return slugs


def append_under_section(body: str, heading: str, content: str) -> str:
    """Append *content* beneath the ``## <heading>`` in *body*.

    Creates the heading at end-of-body if absent.  If the section already
    has content, the new text is appended at the end of that section (before
    the next heading of equal or higher level).  Returns the updated body.
    """
    pattern = re.compile(r"^## " + re.escape(heading) + r"\s*$", re.MULTILINE)
    m = pattern.search(body)

    if m:
        # Section exists — find the end of this section (next ## or # heading,
        # or end-of-string).
        after_heading = body[m.end():]
        next_h = re.search(r"^#{1,2}\s+", after_heading, re.MULTILINE)

        if next_h:
            insert_pos = m.end() + next_h.start()
            # Insert content with surrounding blank lines
            body = body[:insert_pos] + content + "\n\n" + body[insert_pos:]
        else:
            # Section runs to end of body
            body = body.rstrip("\n") + "\n\n" + content + "\n"
    else:
        # Section does not exist — create it at end of body
        if body and not body.endswith("\n"):
            body += "\n"
        body += f"\n## {heading}\n\n{content}\n"

    return body


def append_member_link(body: str, title: str, slug: str) -> str:
    """Append ``- [title](slug.md)`` under ``## Members`` in *body*.

    Creates the heading if absent.  Returns the updated body.
    """
    link_line = f"- [{title}]({slug}.md)"

    if "## Members" not in body:
        # Create the section
        if body and not body.endswith("\n"):
            body += "\n"
        return body + f"\n## Members\n\n{link_line}\n"

    # Heading exists — insert after it, before the next content.
    # Find the position right after "## Members\n"
    idx = body.index("## Members") + len("## Members")
    rest = body[idx:]

    # Skip any blank lines after the heading
    insert_at = idx
    while insert_at < len(body) and body[insert_at] == "\n":
        insert_at += 1

    # If there's already content under the heading, prepend with a newline
    # separator; otherwise just add the link.
    if insert_at < len(body) and body[insert_at] not in ("", "\n"):
        # There's existing content — insert before it
        return body[:insert_at] + f"\n{link_line}\n" + body[insert_at:]
    else:
        # Empty section — just add the link
        return body[:insert_at] + f"\n{link_line}\n" + body[insert_at:]


# ─── lint_graph helpers ──────────────────────────────────────────────────────

def _has_wikilink_syntax(text: str) -> bool:
    """Return True if *text* contains Obsidian WikiLink syntax ``[[...]]``."""
    return bool(_WIKILINK_RE.search(text))


def _is_valid_slug(slug: str) -> bool:
    """Return True if *slug* is valid: lowercase ASCII kebab-case, alphanumeric + hyphens.

    Must match what ``normalize_slug`` would produce for a well-formed input:
    only lowercase ASCII letters, digits, and hyphens; no leading/trailing hyphens;
    no consecutive hyphens.
    """
    if not slug:
        return False
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        return False
    return True


def _parse_frontmatter_safe(text: str) -> tuple[dict[str, Any], str, str | None]:
    """Parse frontmatter, returning (fm_dict, body, error_or_none).

    Returns ({}, text, error_msg) when the YAML is syntactically malformed.
    Returns ({}, text, None) when no frontmatter delimiter is found.
    """
    if not text.startswith("---"):
        return {}, text, None

    try:
        end = text.index("---", 3)
    except ValueError:
        return {}, text, None

    yaml_block = text[3:end]
    body = text[end + 3:]
    if body.startswith("\n"):
        body = body[1:]

    try:
        fm = yaml.safe_load(yaml_block) or {}
        if not isinstance(fm, dict):
            return {}, body, f"frontmatter is not a mapping (got {type(fm).__name__})"
        return fm, body, None
    except yaml.YAMLError as exc:
        return {}, body, f"malformed YAML in frontmatter: {exc}"


def _extract_md_link_targets(body: str) -> list[str]:
    """Return all .md link targets from standard Markdown links in *body*."""
    targets: list[str] = []
    for m in _MD_LINK_RE.finditer(body):
        target = m.group(2)
        if target.endswith(".md"):
            targets.append(target[:-3])  # strip .md to get slug
    return targets


def lint_graph(vault: Path) -> list[Finding]:
    """Report-only vault lint.  Returns structured findings.

    Never modifies files or creates git commits.

    Checks (spec §3 — lint_graph):
      1. Broken links — standard Markdown link target slug does not exist.
      2. Orphan notes — concept/synthesis not reachable from any MOC via
         the membership graph (root MOC is exempt per spec §5 invariant 1).
      3. Malformed or missing required frontmatter.
      4. WikiLink syntax occurrences (``[[...]]``).
      5. Slug-format violations (filename not valid lowercase kebab-case ASCII).

    Returns findings sorted by (category, slug) for deterministic output.
    """
    from librarian.vault import NOTES_DIR

    notes_dir = vault / NOTES_DIR
    if not notes_dir.exists():
        return []

    # ── Build note registry: slug -> (text, fm, body, fm_error) ──────────
    registry: dict[str, tuple[str, dict[str, Any], str, str | None]] = {}
    for md_path in sorted(notes_dir.glob("*.md")):
        slug = md_path.stem
        try:
            text = md_path.read_text(encoding="utf-8")
        except OSError:
            continue
        fm, body, fm_error = _parse_frontmatter_safe(text)
        registry[slug] = (text, fm, body, fm_error)

    known_slugs = set(registry.keys())
    findings: list[Finding] = []

    # ── Track MOC membership for orphan detection ────────────────────────
    moc_members: dict[str, set[str]] = {}  # moc_slug -> {member_slugs}
    note_mocs: dict[str, set[str]] = {}    # note_slug -> {moc_slugs}

    # ── Per-note checks ──────────────────────────────────────────────────
    for slug in sorted(registry):
        text, fm, body, fm_error = registry[slug]

        # --- Frontmatter: malformed YAML ---
        if fm_error is not None:
            findings.append(Finding(
                category=CATEGORY_FRONTMATTER,
                severity="error",
                slug=slug,
                message=fm_error,
            ))

        # --- Frontmatter: missing required fields ---
        for field in _REQUIRED_FM_FIELDS:
            if field not in fm:
                findings.append(Finding(
                    category=CATEGORY_FRONTMATTER,
                    severity="error",
                    slug=slug,
                    message=f"required field missing: {field}",
                ))

        # --- Frontmatter: invalid type value ---
        if "type" in fm and fm["type"] not in _VALID_TYPES:
            findings.append(Finding(
                category=CATEGORY_FRONTMATTER,
                severity="error",
                slug=slug,
                message=f"invalid type: {fm['type']!r} (expected one of {_VALID_TYPES})",
            ))

        # --- WikiLink syntax ---
        if _has_wikilink_syntax(text):
            findings.append(Finding(
                category=CATEGORY_WIKILINK,
                severity="warning",
                slug=slug,
                message="WikiLink syntax ([[...]]) detected; use standard Markdown links",
            ))

        # --- Broken links: standard Markdown links to .md files ---
        link_targets = _extract_md_link_targets(body)
        for target in sorted(set(link_targets)):
            if target not in known_slugs:
                findings.append(Finding(
                    category=CATEGORY_BROKEN_LINK,
                    severity="error",
                    slug=slug,
                    message=f"broken link: target '{target}.md' does not exist",
                ))

        # --- Build membership graph from MOCs ---
        if fm.get("type") == "moc":
            members = set(parse_member_links(body))
            moc_members[slug] = members
            for member_slug in members:
                note_mocs.setdefault(member_slug, set()).add(slug)

        # --- Note-side MOC references (## MOCs section) ---
        # Also parse MOCs listed in the note's own MOCs section
        moc_section_match = re.search(r"^## MOCs\s*$", body, re.MULTILINE)
        if moc_section_match:
            after = body[moc_section_match.end():]
            next_h = re.search(r"^#{1,2}\s+", after, re.MULTILINE)
            section = after[:next_h.start()] if next_h else after
            for line in section.splitlines():
                m = _MEMBER_LINK_RE.match(line)
                if m:
                    ref_slug = m.group(1).removesuffix(".md")
                    note_mocs.setdefault(slug, set()).add(ref_slug)

        # --- Slug-format violation ---
        if not _is_valid_slug(slug):
            findings.append(Finding(
                category=CATEGORY_SLUG_FORMAT,
                severity="error",
                slug=slug,
                message=(
                    f"slug '{slug}' is not valid lowercase kebab-case ASCII; "
                    f"expected format like 'my-concept'"
                ),
            ))

    # ── Orphan detection: MOC-reachability graph traversal ───────────────
    # A note is an orphan if it is type concept/synthesis and not reachable
    # from the root MOC through the membership graph.
    # root MOC itself is exempt per spec §5 invariant 1.

    # BFS from root through MOC membership edges
    ROOT_SLUG = "root"
    visited: set[str] = set()
    queue: list[str] = [ROOT_SLUG]

    while queue:
        current = queue.pop(0)
        if current in visited:
            continue
        visited.add(current)
        # Follow MOC member edges
        for member in moc_members.get(current, set()):
            if member not in visited:
                queue.append(member)

    # Check for orphan concepts/syntheses
    for slug in sorted(registry):
        _, fm, _, _ = registry[slug]
        note_type = fm.get("type")
        # Only concept and synthesis notes can be orphans
        if note_type not in ("concept", "synthesis"):
            continue
        # Root MOC is exempt (shouldn't be concept/synthesis, but be safe)
        if slug == ROOT_SLUG:
            continue
        if slug not in visited:
            findings.append(Finding(
                category=CATEGORY_ORPHAN,
                severity="error",
                slug=slug,
                message=f"orphan: not reachable from root MOC via membership graph",
            ))

    # Sort for deterministic output
    findings.sort(key=lambda f: (f.category, f.slug, f.message))
    return findings

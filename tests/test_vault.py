"""Unit tests for librarian.vault — slice 1 primitives.

Every test uses a fresh tmp directory as vault to avoid cross-test leakage.
"""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

from librarian.vault import (
    VALID_TYPES,
    auto_commit,
    init_vault,
    normalize_slug,
    parse_frontmatter,
    serialize_frontmatter,
    utc_now_iso,
    validate_frontmatter,
)


# ─── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture()
def tmp_vault(tmp_path: Path) -> Path:
    """A tmp directory used as vault root."""
    return tmp_path / "vault"


@pytest.fixture()
def initialized_vault(tmp_vault: Path) -> Path:
    """A vault that has been through init_vault()."""
    init_vault(tmp_vault)
    return tmp_vault


# ─── normalize_slug ──────────────────────────────────────────────────────────

class TestNormalizeSlug:
    def test_simple_ascii(self) -> None:
        assert normalize_slug("reinforcement learning") == "reinforcement-learning"

    def test_uppercase_and_spaces(self) -> None:
        assert normalize_slug("Reinforcement Learning") == "reinforcement-learning"

    def test_underscores_converted(self) -> None:
        assert normalize_slug("my_cool_concept") == "my-cool-concept"

    def test_mixed_separators(self) -> None:
        assert normalize_slug("foo bar_baz-qux") == "foo-bar-baz-qux"

    def test_leading_trailing_whitespace_stripped(self) -> None:
        assert normalize_slug("  OOP Patterns  ") == "oop-patterns"

    def test_punctuation_removed(self) -> None:
        assert normalize_slug("C++ templates?") == "c-templates"

    def test_unicode_diacritics_stripped(self) -> None:
        assert normalize_slug("café résumé") == "cafe-resume"

    def test_already_normalized(self) -> None:
        assert normalize_slug("machine-learning") == "machine-learning"

    def test_single_word(self) -> None:
        assert normalize_slug("Python") == "python"

    def test_digits_preserved(self) -> None:
        assert normalize_slug("web 2.0") == "web-2-0"

    def test_multiple_hyphens_collapsed(self) -> None:
        assert normalize_slug("a--b__c  d") == "a-b-c-d"

    def test_empty_after_normalize_raises(self) -> None:
        with pytest.raises(ValueError, match="empty"):
            normalize_slug("!!!")

    def test_empty_string_raises(self) -> None:
        with pytest.raises(ValueError, match="empty"):
            normalize_slug("")

    def test_only_emoji_raises(self) -> None:
        with pytest.raises(ValueError, match="empty"):
            normalize_slug("😀🎉")


# ─── utc_now_iso ──────────────────────────────────────────────────────────────

class TestUtcNowIso:
    def test_format(self) -> None:
        ts = utc_now_iso()
        # Must end with Z and be parseable
        assert ts.endswith("Z")
        assert len(ts) == 20  # YYYY-MM-DDTHH:MM:SSZ

    def test_is_utc(self) -> None:
        from datetime import datetime, timezone
        ts = utc_now_iso()
        parsed = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        # Should be within 2 seconds of now
        diff = abs((datetime.now(timezone.utc) - parsed).total_seconds())
        assert diff < 2


# ─── parse_frontmatter / serialize_frontmatter ───────────────────────────────

class TestFrontmatterRoundtrip:
    SAMPLE_FM = {
        "type": "concept",
        "title": "Test",
        "description": "A test concept.",
        "tags": ["test"],
        "created": "2026-07-12T14:00:00Z",
        "updated": "2026-07-12T14:00:00Z",
    }

    def test_roundtrip(self) -> None:
        body = "## Summary\n\nSome content.\n"
        text = serialize_frontmatter(self.SAMPLE_FM, body)
        fm, parsed_body = parse_frontmatter(text)
        assert fm == self.SAMPLE_FM
        assert parsed_body == body

    def test_parse_no_frontmatter(self) -> None:
        fm, body = parse_frontmatter("just plain text")
        assert fm == {}
        assert body == "just plain text"

    def test_parse_malformed_delimiter(self) -> None:
        fm, body = parse_frontmatter("---\nno closing delimiter\nstill going")
        assert fm == {}
        assert body == "---\nno closing delimiter\nstill going"

    def test_serialize_empty_body(self) -> None:
        text = serialize_frontmatter({"type": "moc"}, "")
        fm, body = parse_frontmatter(text)
        assert fm == {"type": "moc"}
        assert body == ""

    def test_serialize_none_values(self) -> None:
        text = serialize_frontmatter({"key": None}, "")
        fm, _ = parse_frontmatter(text)
        assert fm == {"key": None}

    def test_parse_multidoc_yaml_not_in_body(self) -> None:
        """Ensure --- inside body is not mistaken for frontmatter close."""
        body = "content\n---\nmore content\n"
        text = serialize_frontmatter(self.SAMPLE_FM, body)
        fm, parsed_body = parse_frontmatter(text)
        assert fm == self.SAMPLE_FM
        assert "---" in parsed_body  # --- inside body is preserved


# ─── validate_frontmatter ────────────────────────────────────────────────────

class TestValidateFrontmatter:
    VALID_FM = {
        "type": "concept",
        "title": "Test",
        "description": "desc",
        "tags": ["t"],
        "created": "2026-07-12T14:00:00Z",
        "updated": "2026-07-12T14:00:00Z",
    }

    def test_valid_concept(self) -> None:
        assert validate_frontmatter(self.VALID_FM) == []

    def test_valid_moc(self) -> None:
        fm = {**self.VALID_FM, "type": "moc"}
        assert validate_frontmatter(fm) == []

    def test_valid_source(self) -> None:
        fm = {**self.VALID_FM, "type": "source"}
        assert validate_frontmatter(fm) == []

    def test_valid_synthesis(self) -> None:
        fm = {**self.VALID_FM, "type": "synthesis"}
        assert validate_frontmatter(fm) == []

    def test_invalid_type(self) -> None:
        fm = {**self.VALID_FM, "type": "article"}
        errors = validate_frontmatter(fm)
        assert any("type" in e for e in errors)

    def test_missing_required_field(self) -> None:
        for field in ("type", "title", "description", "tags", "created", "updated"):
            partial = {k: v for k, v in self.VALID_FM.items() if k != field}
            errors = validate_frontmatter(partial)
            assert any(field in e for e in errors), f"expected error for missing {field}"

    def test_title_wrong_type(self) -> None:
        fm = {**self.VALID_FM, "title": 123}
        errors = validate_frontmatter(fm)
        assert any("title" in e and "string" in e for e in errors)

    def test_description_wrong_type(self) -> None:
        fm = {**self.VALID_FM, "description": True}
        errors = validate_frontmatter(fm)
        assert any("description" in e and "string" in e for e in errors)

    def test_tags_wrong_type(self) -> None:
        fm = {**self.VALID_FM, "tags": "solo"}
        errors = validate_frontmatter(fm)
        assert any("tags" in e and "list" in e for e in errors)

    def test_created_wrong_type(self) -> None:
        fm = {**self.VALID_FM, "created": 1234}
        errors = validate_frontmatter(fm)
        assert any("created" in e and "string" in e for e in errors)

    def test_require_all_false(self) -> None:
        """When require_all=False, missing fields are tolerated."""
        errors = validate_frontmatter({"type": "concept"}, require_all=False)
        assert errors == []

    def test_require_all_false_still_validates_present_fields(self) -> None:
        errors = validate_frontmatter({"type": "garbage"}, require_all=False)
        assert any("type" in e for e in errors)

    def test_all_valid_types_accepted(self) -> None:
        for t in VALID_TYPES:
            fm = {**self.VALID_FM, "type": t}
            assert validate_frontmatter(fm) == [], f"type={t!r} should be valid"


# ─── init_vault ──────────────────────────────────────────────────────────────

class TestInitVault:
    def test_creates_git_repo(self, tmp_vault: Path) -> None:
        init_vault(tmp_vault)
        assert (tmp_vault / ".git").is_dir()

    def test_creates_notes_dir(self, tmp_vault: Path) -> None:
        init_vault(tmp_vault)
        assert (tmp_vault / "notes").is_dir()

    def test_creates_root_moc(self, tmp_vault: Path) -> None:
        init_vault(tmp_vault)
        root = tmp_vault / "notes" / "root.md"
        assert root.exists()
        content = root.read_text(encoding="utf-8")
        fm, body = parse_frontmatter(content)
        assert fm["type"] == "moc"
        assert fm["title"] == "Root"
        assert fm["description"] == "Root map of content for the vault."
        assert "root" in fm["tags"]
        assert "moc" in fm["tags"]
        assert body == ""

    def test_root_frontmatter_valid(self, tmp_vault: Path) -> None:
        init_vault(tmp_vault)
        root = tmp_vault / "notes" / "root.md"
        fm, _ = parse_frontmatter(root.read_text(encoding="utf-8"))
        assert validate_frontmatter(fm) == []

    def test_initial_commit_exists(self, tmp_vault: Path) -> None:
        init_vault(tmp_vault)
        result = subprocess.run(
            ["git", "log", "--oneline"],
            cwd=tmp_vault,
            capture_output=True,
            text=True,
            check=True,
        )
        assert "create: root" in result.stdout

    def test_idempotent(self, tmp_vault: Path) -> None:
        """Running init twice does not error or create duplicate commits beyond the first."""
        init_vault(tmp_vault)
        init_vault(tmp_vault)
        result = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=tmp_vault,
            capture_output=True,
            text=True,
            check=True,
        )
        assert result.stdout.strip() == "1"

    def test_root_moc_slug_is_root(self, tmp_vault: Path) -> None:
        """Slug 'root' is canonical per user-approved convention."""
        init_vault(tmp_vault)
        assert (tmp_vault / "notes" / "root.md").exists()


# ─── auto_commit ─────────────────────────────────────────────────────────────

class TestAutoCommit:
    def test_commits_changes(self, initialized_vault: Path) -> None:
        # Create a new file
        (initialized_vault / "notes" / "test.md").write_text("content\n", encoding="utf-8")
        sha = auto_commit(initialized_vault, "create: test")
        assert len(sha) >= 7  # short hash

        result = subprocess.run(
            ["git", "log", "--oneline", "-1"],
            cwd=initialized_vault,
            capture_output=True,
            text=True,
            check=True,
        )
        assert "create: test" in result.stdout

    def test_commit_message_format(self, initialized_vault: Path) -> None:
        (initialized_vault / "notes" / "x.md").write_text("x\n", encoding="utf-8")
        auto_commit(initialized_vault, "enrich: x Summary")
        result = subprocess.run(
            ["git", "log", "--oneline", "-1"],
            cwd=initialized_vault,
            capture_output=True,
            text=True,
            check=True,
        )
        assert "enrich: x Summary" in result.stdout

    def test_returns_short_hash(self, initialized_vault: Path) -> None:
        (initialized_vault / "notes" / "y.md").write_text("y\n", encoding="utf-8")
        sha = auto_commit(initialized_vault, "create: y")
        # Should be hex characters
        assert all(c in "0123456789abcdef" for c in sha)

    def test_allow_empty_commit(self, initialized_vault: Path) -> None:
        """auto_commit succeeds even with no changes (--allow-empty)."""
        sha = auto_commit(initialized_vault, "noop")
        assert len(sha) >= 7


# ─── Integration: frontmatter + init + commit ────────────────────────────────

class TestIntegration:
    def test_create_note_with_valid_frontmatter_and_commit(self, initialized_vault: Path) -> None:
        """End-to-end: serialize a concept, write it, commit it."""
        fm = {
            "type": "concept",
            "title": "Reinforcement Learning",
            "description": "Learning via reward signals.",
            "tags": ["ai", "training"],
            "created": utc_now_iso(),
            "updated": utc_now_iso(),
        }
        text = serialize_frontmatter(fm, "## Summary\n\nPlaceholder.\n")
        slug = normalize_slug("Reinforcement Learning")
        note_path = initialized_vault / "notes" / f"{slug}.md"
        note_path.write_text(text, encoding="utf-8")

        sha = auto_commit(initialized_vault, f"create: {slug}")

        # Verify file
        read_back = note_path.read_text(encoding="utf-8")
        fm_back, body_back = parse_frontmatter(read_back)
        assert fm_back["type"] == "concept"
        assert fm_back["title"] == "Reinforcement Learning"
        assert validate_frontmatter(fm_back) == []
        assert "## Summary" in body_back

        # Verify commit
        result = subprocess.run(
            ["git", "log", "--oneline"],
            cwd=initialized_vault,
            capture_output=True,
            text=True,
            check=True,
        )
        assert "create: reinforcement-learning" in result.stdout
        assert sha  # non-empty return

# AGENTS.md — Librarian MCP Server

Instructions for any coding agent (pi, Claude Code, subagents) working in this repo.

## What this project is

A Python + FastMCP server ("the Librarian") that mediates all AI-agent access to a
personal Obsidian knowledge vault. Agents call semantic tools instead of touching
files. The vault is OKF-compliant Markdown, git-backed, functioning as the user's
second brain.

**`spec.md` is the single source of truth.** Every design decision was made
explicitly (17-entry decision log at the bottom of spec.md). Read spec.md fully
before writing any code. If code and spec disagree, the spec wins; if the spec is
genuinely ambiguous or wrong, stop and ask the user — do not improvise a design
decision.

## Hard rules

1. **Do not re-litigate spec decisions.** Hybrid search (lexical + semantic via
   fastembed), markdown links (not WikiLinks), flat directory (not folders),
   report-only lint, slug-as-ID — all deliberate. Dedup remains lexical (spec §5);
   do not swap it to embeddings. Deferred features (spec §6) stay deferred; do not
   build them "while you're in there."
2. **Invariants are server-enforced, never prompt-enforced.** The five-plus-one
   invariants in spec §5 must be impossible to violate through the tool API. Tests
   must prove each one rejects violating input.
3. **Timestamps come from the server clock**, never from tool arguments.
4. **`type: source` notes are immutable** after creation — enrich must reject them.
5. **Every mutating tool call ends with a git commit.** If the write succeeded but
   the commit failed, surface an error — never leave the vault silently uncommitted.
6. **No new dependencies without user approval.** Target stack: Python 3.11+,
   `fastmcp`, `pyyaml`, `fastembed`, stdlib. Nothing else without asking.

## Build conventions

- Single package, small: `librarian/` with `server.py` (FastMCP tool defs),
  `vault.py` (file I/O, frontmatter, slugs), `search.py` (hybrid query),
  `embed.py` (fastembed model + vector index), `linkgraph.py` (link parsing,
  MOC wiring, lint). Don't over-split.
- Tool contracts (names, params, error strings) exactly as spec §3. The
  `query_knowledge` contract must stay backend-agnostic (semantic swap later).
- Errors returned to the calling agent must be instructive: dedup rejection lists
  the matching slugs and says "enrich or pass force=true"; missing MOC says
  "create the MOC explicitly first."
- Slug normalization: lowercase, kebab-case, ASCII. One function, used everywhere.
- Vault init (first run): create root MOC (the only note exempt from MOC
  membership), `git init` if absent.

## Verification

- `pytest` is the check command. Every invariant in spec §5 gets a test that
  attempts to violate it through the public tool API and asserts rejection.
- Integration test: temp vault → create MOC → create concept → enrich → query →
  lint clean → git log shows one commit per mutation.
- Run tests before claiming any task complete. Subagent self-reports are not
  evidence; the orchestrator re-runs the check.

## For subagent orchestration

- Delegate in vertical slices (one tool end-to-end incl. tests), not horizontal
  layers. `vault.py` primitives first — everything depends on them.
- Every delegation carries: goal, file boundary, check command (`pytest path/to/test`),
  stop rule ("if spec ambiguous, escalate — don't guess").
- Never let two subagents write the same file concurrently.
- Reject subagent output that adds dependencies, touches files outside its boundary,
  or ships "helpful extras" beyond the stated goal.

## Out of scope for this repo

The vault itself lives elsewhere (path via `--vault` / `LIBRARIAN_VAULT`). This repo
is the server only. Do not commit vault contents, test vaults (use tmp dirs), or
user knowledge here.

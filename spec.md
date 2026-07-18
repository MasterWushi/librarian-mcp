# Librarian MCP Server — Specification

A local MCP server ("the Librarian") that mediates all AI-agent access to a personal
knowledge vault. Agents never touch the filesystem directly; they call the Librarian's
semantic tools. The vault is a directory of OKF-compliant Markdown files, browsable as
an Obsidian vault.

**Purpose:** a second brain. The user pastes high-level knowledge from industry experts
(articles, threads, talks) related to projects they are building; agents distill it into
linked concept notes. Later sessions read the graph back as context to evaluate,
discuss, and build on that knowledge.

Status: **specified, implementation in progress.** This document is the blueprint. All
decisions below were made explicitly during a grilling session on 2026-07-12; see
decision log for later updates.

---

## 1. Foundation

| Decision | Choice |
|---|---|
| Vault | Fresh, dedicated Obsidian vault. Librarian owns all of it. No pre-existing notes. |
| Language / framework | Python + **FastMCP** |
| Transport | stdio (launched by the MCP client, e.g. pi.dev) |
| Configuration | `--vault <path>` CLI arg (or `LIBRARIAN_VAULT` env var) in the MCP client's server registration. No config file in v1 — tunables (seed cap, similarity threshold) are code constants, promoted to a config file only when real tuning demands it. |
| Version control | Vault is a git repository (`git init` on first run if absent). The Librarian **auto-commits after every mutating tool call**. Commit messages: `create: <slug>`, `enrich: <slug> <section>`. History is the undo/audit mechanism; noise is acceptable. |

## 2. Vault structure

- **Flat layout.** All notes live in one directory (`notes/`). No topic folders.
- **Categories are MOC notes** (Map of Content): a note with `type: moc` whose body
  lists links to member concepts. A concept may belong to multiple MOCs.
- **OKF-compliant** (Open Knowledge Format v0.1, Google Cloud). Every note is Markdown
  with YAML frontmatter; `type` is the one field OKF itself mandates.
- **Standard Markdown links, not WikiLinks.** Links are `[Title](slug.md)`. Obsidian
  resolves these fine (graph view and backlinks work); strict OKF compliance and
  portability are preserved. WikiLinks (`[[...]]`) are forbidden — lint flags them.

### Note types (v1)

| `type` | Purpose |
|---|---|
| `moc` | Category / map-of-content note. Body contains the member link list. |
| `concept` | A distilled idea, claim, technique, or pattern. |
| `source` | Raw or excerpted source material (pasted article, expert thread). **Immutable after creation** — `enrich_concept` rejects `type: source` targets. Concepts extracted from it link back to it in their `## Sources` section. |
| `synthesis` | Agent-generated analysis filed back from a discussion: a comparison, an evaluation, a connection discovered while querying. Distinguishes "distilled from an expert" (`concept`) from "we concluded this together." |

The set is open per OKF; these four are what the tools know about.

### Identity

- **The filename slug is the canonical ID.** `reinforcement-learning.md` → slug
  `reinforcement-learning`.
- Slugs are normalized by the Librarian at creation: lowercase, kebab-case, ASCII only.
- **No renames in v1.** Choose slugs carefully at creation. Hand-renames done in
  Obsidian will surface as broken links in `lint_graph`.

### Frontmatter schema

Required on every note (creation is rejected without them):

```yaml
type: concept          # moc | concept | source
title: Reinforcement Learning
description: One-sentence summary used by search and the vault seed.
tags: [ai, training]
created: 2026-07-12T14:03:00Z   # auto-stamped by the tool, never agent-supplied
updated: 2026-07-12T14:03:00Z   # auto-stamped on every enrich
```

Optional:

```yaml
source: some-expert-article    # slug of a `type: source` note, or a bare URL
```

Timestamps are always written by the Librarian, not accepted from the agent (agents
fabricate dates).

### Body conventions

Concept bodies use conventional sections that `enrich_concept` targets:

```markdown
## Summary
## Details
## Sources
```

Sections are created on demand; not all must exist.

## 3. Tools

Six tools. All writes go through the Librarian; agents get no raw filesystem access.

### `get_vault_seed()`
Injected at session start. Returns a bounded map of the vault:
- Every MOC: name + description + member count.
- The N most recently modified concepts (recency signals active threads).
- Hard cap ~40 lines regardless of vault size. Never full member lists.

### `query_knowledge(query, [type], [tags])`
**Hybrid semantic + lexical search.** Free-text relevance is embedding-based
(local `fastembed` ONNX model, offline after first run); exact-match filters for
`type` and `tags` remain lexical. A small lexical boost preserves exact slug/title/tag
lookups at the top of results. Returns matched slugs with title, description, and a
snippet — the same stable 4-key dict the contract has always returned.

**Dedup stays lexical.** `create_concept`'s hard dedup check (`find_near_duplicates`)
uses slug/title/tag similarity, not embeddings. Semantic dedup is deferred until
lexical dedup demonstrably fails.

### `read_concept(slug)`
Returns the full note (frontmatter + body). Required before enriching — searching
is not reading.

### `create_concept(slug, type, title, description, tags, moc, body, [source], [force])`
Creates a new OKF note. Enforced invariants:

1. **Hard dedup check.** Runs lexical similarity (slug/title/tags) against existing
   notes. On a hit, the call is **rejected** with the matching slugs listed and the
   instruction to enrich instead — unless `force=true` is passed explicitly.
2. **Required MOC, bidirectional wiring.** `moc` must name an *existing* MOC note.
   The tool writes the new concept AND appends a link to it in the MOC's member list.
   Both directions in one atomic operation. If the MOC doesn't exist, the call errors —
   the agent must create the MOC explicitly first (no silent taxonomy growth).
3. Slug normalization, required-frontmatter validation, timestamp stamping.
4. Auto-commit.

MOCs themselves are created via `create_concept` with `type: moc` (a root MOC or a
parent MOC serves as their `moc` anchor; the single root MOC is created at vault init
and is the one note exempt from the MOC-membership requirement).

### `enrich_concept(slug, section, content)`
**Rejects `type: source` targets** — source notes are immutable evidence; agents never
rewrite the expert's words. **Section-targeted append.** Appends `content` under the `## <section>` heading,
creating the heading if absent. Never blind-appends to end of file, never rewrites
existing content. Updates the `updated` timestamp. Auto-commits.

A rewrite/merge-style tool is deliberately deferred until git history has proven
itself as a safety net.

### `lint_graph()`
**Report-only** — never modifies files. Returns structured findings:
- Broken links (target slug doesn't exist)
- Orphans (concept not reachable from any MOC)
- Malformed or missing required frontmatter
- WikiLink syntax occurrences
- Slug-format violations (from hand-created files)

The agent repairs findings using the existing write tools. Auto-fix is deferred; if
the same mechanical fixes recur, promote those specific classes to auto-fix.

## 4. Behavioral rules (agent-side, reinforced server-side)

- **Explicit control.** The Librarian writes only when the user commands it (e.g.
  "extract and save the concepts from this article"). No passive/background writing.
- **Enrich before create.** Agents must `query_knowledge` before `create_concept`.
  The server backstops this with the hard dedup check — the invariant holds even
  against a lazy agent.
- **Keep sources.** When the user pastes expert material, the default flow is:
  create a `type: source` note holding the raw material (or key excerpts + origin
  link), then extract concepts that link back to it in `## Sources`. Distillation is
  lossy; provenance is the value — later evaluation sessions argue against the
  expert's actual words, not a summary of them.
- **File answers back.** Valuable query answers — comparisons, evaluations,
  connections discovered in discussion — are filed into the vault as `type: synthesis`
  notes rather than dying in chat history. Explorations compound just like ingested
  sources (Karpathy's key compounding insight).
- **Flag contradictions on ingest.** When a new source contradicts an existing
  concept, the agent appends the tension to the concept (e.g. under `## Details`:
  "Contradicted by [Source X](...): ...") rather than silently overwriting or ignoring
  it. Disagreement between experts is signal, not noise.

## 4b. Semantic health-check (prompt-level workflow, not a tool)

`lint_graph` stays mechanical by design — contradiction-hunting is LLM judgment, not
code. Periodically, the user invokes a health-check session where the agent uses
`get_vault_seed` / `query_knowledge` / `read_concept` to hunt for:

- Contradictions between notes
- Stale claims superseded by newer sources
- Concepts mentioned in bodies but lacking their own note
- Missing cross-references between related notes
- Data gaps worth a web search or a new source

Findings are repaired with the existing write tools (`enrich_concept`,
`create_concept`) or surfaced to the user as suggested reading.

## 5. Invariants (enforced in code, not prompts)

1. Every concept belongs to at least one MOC (guaranteed at creation, checked by lint).
2. No near-duplicate creation without an explicit `force=true`.
3. Every mutation is an individual git commit — every agent write is revertible.
4. Every note has valid required frontmatter (guaranteed at creation).
5. Only standard Markdown links in the graph.
6. `type: source` notes are immutable after creation (enforced by `enrich_concept`).

## 6. Deliberately deferred (do not build in v1)

- Semantic dedup (lexical dedup is current; revisit when it demonstrably fails)
- Rename support (`rename_concept` with inbound-link rewriting)
- Auto-fix lint
- Rewrite-style enrich (full-body merge)
- Config file (promote from CLI arg when settings multiply)
- Multi-vault / multi-user anything
- Chronological `log.md` (Karpathy pattern) — git auto-commit already provides the
  mutation timeline; a separate log is duplicate bookkeeping. Only loss: queries
  aren't logged. Acceptable.

## 7. Decision log

| # | Decision | Choice |
|---|---|---|
| 1 | Vault | Fresh dedicated vault |
| 2 | Search | Lexical now, stable contract for semantic later |
| 3 | Categories | MOC notes, flat directory |
| 4 | Links | Standard Markdown links (strict OKF), not WikiLinks |
| 5 | Identity | Filename slug, no renames v1 |
| 6 | Enrich | Section-targeted append; `read_concept` added; git-backed vault |
| 7 | MOC wiring | `create_concept` wires both directions; `moc` param required; no silent MOC creation |
| 8 | Lint | Report-only |
| 9 | Dedup | Hard server-side check with `force` escape hatch |
| 10 | Git | Auto-commit every mutation |
| 11 | Seed | MOC map + counts + recent notes, capped |
| 12 | Frontmatter | Required type/title/description/tags; auto timestamps; optional `source` |
| 13 | Config | CLI arg / env var; config file deferred |
| 14 | Sources | Kept as `type: source` notes; concepts link back |
| 15 | Source immutability | `enrich_concept` rejects `type: source` targets (Karpathy gist review) |
| 16 | Answers compound | `type: synthesis` notes; file valuable answers back into vault |
| 17 | Semantic lint | Prompt-level health-check workflow; `lint_graph` stays mechanical; contradictions flagged on ingest; `log.md` skipped (git covers it) |
| 18 | Hybrid search | Semantic search adopted 2026-07-13 per user request. Local hybrid via fastembed (ONNX, offline). Dedup remains lexical/Levenshtein — no change to `find_near_duplicates`. |

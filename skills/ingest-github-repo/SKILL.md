---
name: ingest-github-repo
description: >
  Ingest a GitHub repository into the Librarian vault. Given a repo URL or
  pasted content, fetch the README and key source files, create an immutable
  source note for provenance, then extract distilled concept notes linked back
  to the source and wired into an MOC. Use when the user pastes a repo link
  and wants its knowledge captured in the vault.
---

# Ingest GitHub Repo

## When to use

The user pastes a GitHub repo URL (or repo content) and wants it distilled
into the vault — not just bookmarked, but broken into reusable concept notes
with full provenance tracking.

## Prerequisites

- The Librarian MCP tools are available (`get_vault_seed`, `query_knowledge`,
  `read_concept`, `create_concept`, `enrich_concept`, `lint_graph`).
- The host agent provides `fetch_content` or an equivalent repository/web-fetch
  tool. This is not a Librarian MCP tool.
- You know which MOC (Map of Content) the repo belongs to. If unsure, ask the
  user or check the vault seed for an appropriate category.

## Procedure

### 1. Survey the repo and build a coverage inventory

Use `fetch_content` on the GitHub repo URL. Before writing any notes,
produce a concise **coverage inventory**:

1. **README/docs inventory** — list every documentation file the repo
   exposes (README, CONTRIBUTING, docs/, etc.) with a one-line summary.
2. **Key workflow / source files** — for repos that define a process
   (CI pipelines, CLI entry points, plugin architecture, etc.), list
   the primary file for each claimed stage. Do not rely on README
   summaries for workflow repositories; inspect the actual files.

   **Lifecycle coverage check.** For process/workflow repos, map the
   planned concepts against the lifecycle stages the repo defines:
   discovery/requirements, specification/design, decomposition/planning,
   implementation/feedback, review/validation. For each stage where the
   repo defines a process, confirm at least one planned concept is backed
   by captured source. If a stage lacks source evidence, report it as a
   gap in the ingestion summary — do not force an empty concept.

3. **Planned note list** — draft the concept notes you intend to
   extract, each with the primary source file(s) that back it.

If the user pasted content directly (not a URL), use that content as-is
and note which files are covered vs. missing from the paste.

### 2. Ensure the target MOC exists

Check the vault seed or call `query_knowledge` to verify the target MOC
already exists.

- If it exists: note its slug and proceed.
- If it does not exist: **create it first** with `create_concept`, setting
  `type: moc`. A parent MOC or the root MOC serves as its `moc` anchor.
  The Librarian rejects wiring a concept into a nonexistent MOC — there is
  no silent MOC creation.

### 3. Create the source note (immutable provenance)

Create one `type: source` note that holds the captured primary text.
Label it honestly:

- **Complete snapshot** — you fetched and pasted the full content of
  every file listed in the coverage inventory. Use this label when the
  source note is a faithful, near-complete record.
- **Selected excerpts** — you captured only parts (e.g. README + a few
  key files from a large repo). State which files are included and which
  were skipped.

```yaml
slug: <repo-name>-source        # e.g. fastapi-source
type: source
title: <Repo Name> — Source
description: <Complete snapshot | Selected excerpts> of <repo URL>.
tags: [repos, <domain-tags>]
moc: <target-moc-slug>
```

Body structure:

```markdown
## Coverage

<Complete snapshot | Selected excerpts> — list of files captured:
- README.md
- <other files>

## README

<pasted README content>

## <additional sections per captured file>

<any additional docs or source captured>
```

Include the repo URL in the `source` frontmatter field for traceability.

**This note is immutable.** The Librarian enforces this — `enrich_concept`
rejects `type: source` targets. Do not attempt to edit it after creation.

### 4. Query before every create (dedup guard)

Before creating each note (including `type: source` notes), call
`query_knowledge` with relevant keywords from the note you plan to create. The Librarian also runs a
hard dedup check server-side, but querying first lets you:

- Discover existing notes that already cover the idea.
- Enrich those notes instead of creating duplicates.
- If the server rejects a near-duplicate, it returns the matching slugs —
  call `enrich_concept` on the existing note or pass `force=true` if the
  overlap is superficial.

### 5. Extract concept notes

Distill the repo's key ideas into `type: concept` notes. Each concept note:

- Has a clear, focused scope (one idea, technique, pattern, or claim).
- Links back to the source note in a `## Sources` section:
  ```markdown
  ## Sources
  - [Repo Name — Source](<source-slug>.md)
  ```
- Is wired to the target MOC via the `moc` parameter on creation.
- Uses conventional body sections (`## Summary`, `## Details`, `## Sources`).

**Extraction rule:** only extract a claim when it is backed by primary
text already captured in the source note. If a concept is implied by the
README but the relevant source file was not fetched, do not assert it as
fact — instead, list it as a **source gap** in the ingestion summary:

> `<concept>`: not extracted — primary source `<file>` was not captured.

Batch creation is safe (the MOC write race is fixed), but review each
concept before creating — quality over speed.

After all concepts are created, proceed to the cross-reference step
below to add `## Related` links.

### 6. Cross-reference related notes

After extracting all concepts, build `## Related` sections to connect
new notes to existing vault knowledge:

1. **Find candidates.** For each new concept, call `query_knowledge`
   with 2-3 key terms. Read the top hits with `read_concept` to verify
   actual relevance — do not rely on keyword overlap alone.
2. **Write directional links.** For each genuinely related note, append
   a `## Related` section (via `enrich_concept`) to the new concept:
   ```markdown
   ## Related
   - [Existing Note Title](existing-note-slug.md) — one sentence
     explaining how this concept connects or differs.
   ```
   One directional explanation is worth more than a list of bare links.
   Limit to 2-4 genuinely useful relationships per note; avoid dense
   all-to-all linking.
3. **Reciprocal links.** When the relationship is bidirectional, add a
   back-reference on the existing note as well. Create the section if
   it does not exist. Do not force reciprocity on every link — only
   when it aids discovery from the other direction.
4. **Verify.** Spot-check one `## Related` section to confirm the
   linked slug exists in the vault.

### 7. Flag contradictions

If a concept extracted from the repo contradicts an existing vault note:

- Do **not** silently overwrite or ignore the contradiction.
- On the existing note, append the tension under `## Details` (or the
  relevant section):
  ```markdown
  Contradicted by [<repo-name>-source](<source-slug>.md): <brief description
  of the disagreement>.
  ```
- Disagreement between experts is signal, not noise. Preserve it.

### 8. Verify

After ingestion:

- Call `get_vault_seed` to confirm the new MOC member count increased.
- Spot-check one concept with `read_concept` to verify the `## Sources`
  backlink is correct.
- Optionally run `lint_graph` to check for broken links or orphans.

## Example flow

```
User: "Ingest https://github.com/fastapi/fastapi"

1. fetch_content → get README + key docs
2. query_knowledge("web frameworks") → find "web-frameworks" MOC exists
3. query_knowledge("fastapi") → no existing source → proceed
4. create_concept(slug="fastapi-source", type="source",
   title="FastAPI — Source", description="Complete snapshot of fastapi repo.",
   tags=[repos, python, web], moc="web-frameworks",
   source="https://github.com/fastapi/fastapi",
   body=<Coverage section + README content — see §3 template>)
5. query_knowledge("dependency injection") → no match → create
6. create_concept(slug="fastapi-dependency-injection", type="concept",
   title="FastAPI Dependency Injection",
   description="How FastAPI resolves declared dependencies.",
   tags=[python, web, dependency-injection], moc="web-frameworks",
   body="## Summary\n...## Sources\n- [FastAPI — Source](fastapi-source.md)")
7. query_knowledge("async python web") → no match → create
8. create_concept(slug="fastapi-async-patterns", type="concept",
   title="FastAPI Async Patterns",
   description="Patterns for asynchronous request handling in FastAPI.",
   tags=[python, web, async], moc="web-frameworks", body=<see §5 template>)
9. get_vault_seed → confirm web-frameworks MOC has new members
```

## What NOT to do

- Do not create concepts without querying first (dedup guard).
- Do not skip the source note — provenance is the whole point.
- Do not edit source notes after creation (the server rejects this).
- Do not create a concept without wiring it to an MOC.
- Do not build folder structures or taxonomies — the vault is flat, MOCs
  are the organizational layer.

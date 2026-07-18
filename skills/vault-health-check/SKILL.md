---
name: vault-health-check
description: >
  Run a semantic health-check session on the Librarian vault. Hunts for
  contradictions between notes, stale claims superseded by newer sources,
  concepts mentioned in bodies but lacking their own note, missing
  cross-references, and data gaps. Uses query_knowledge and read_concept
  for analysis; repairs findings with enrich_concept and create_concept.
---

# Vault Health Check

## When to use

Periodically, or when the user says "check the vault" / "health check" /
"find gaps." This is a prompt-level workflow — `lint_graph` handles
mechanical checks (broken links, orphans, WikiLinks, frontmatter), but
contradiction-hunting and gap-finding require LLM judgment that no code
can provide.

## Prerequisites

- The Librarian MCP tools are available (`get_vault_seed`, `query_knowledge`,
  `read_concept`, `create_concept`, `enrich_concept`, `lint_graph`).
- Sufficient context window to read multiple notes — this workflow is
  read-heavy.

## Read-only mode

When the user requests a read-only health check (or "audit"), perform all
analysis steps but do **not** call `create_concept` or `enrich_concept`.
Surface all findings as a structured report. Present proposed repairs with
the exact enrich/create calls that would fix them. Proposed calls await
authorization before execution.

## Procedure

### 1. Mechanical lint (baseline)

Call `lint_graph` first. This catches structural issues cheaply:

- **Broken links** — target slug doesn't exist. Fix: create the missing
  note, or surface for manual correction of the referencing note.
- **Orphans** — concept not reachable from any MOC. Fix: wire it into an
  appropriate MOC by enriching the MOC's member list, or delete if abandoned.
- **Malformed frontmatter** — missing required fields. Fix: surface to the
  user (server rejects creation of malformed notes, so this indicates
  hand-edited files).
- **WikiLink syntax** — `[[...]]` found. `enrich_concept` is append-only
  and cannot replace inline text. Surface these as **manual repairs**:
  the user must edit the note to replace `[[...]]` with standard
  `[Title](slug.md)` links. Include the exact replacement in the report.
- **Slug violations** — non-kebab-case or non-ASCII slugs. Fix: surface to
  the user (no rename support in v1).

Address all lint findings before proceeding to semantic checks.

### 2. Load the vault map

Call `get_vault_seed` to get:

- All MOCs with their descriptions and member counts.
- The most recently modified concepts.

This gives you the vault's shape. Note which MOCs are large (many members)
vs. thin (few members). Thin MOCs (≤2 members) may signal:

- **Underpopulated taxonomy** — the MOC covers a real domain but has too few
  members to be useful. Flag it; suggest hunting for or creating concepts to
  populate it.
- **Premature splitting** — the domain is too narrow for a standalone MOC.
  Flag it; suggest merging members into a parent MOC if one exists.

Also scan note titles and tags for **misplacement**: a note clearly about
topic X that lives only in MOC Y. Since there is no move tool, preserve its
existing membership and add it to the correct MOC.

- For `type: concept`, `type: synthesis`, and `type: moc`, maintain both sides:
  enrich the target MOC's `Members` section with the note link, then enrich the
  note's `MOCs` section with the MOC link. Pass section names without the `##`
  prefix. In read-only mode, present both calls and await authorization.
- For `type: source`, enrich only the target MOC's `Members` section. Sources
  are immutable, so their `## MOCs` backlink cannot be updated through the MCP.
  This expected one-sided membership is not a lint error or broken graph.

### 3. Contradiction hunting

For each MOC (prioritize the largest or most active):

1. Call `query_knowledge` with the MOC's domain keywords to surface related
   concepts.
2. Read the full bodies of likely pairs (`read_concept`) looking for:
   - **Direct contradictions** — two concepts asserting incompatible claims.
   - **Tension** — concepts that frame the same topic from opposing
     perspectives without acknowledging each other.
3. When a contradiction is found:
   - Do NOT silently overwrite or delete either note.
   - Read both notes fully before annotating.
   - Determine which note has the older `updated` timestamp — that is the
     claim more likely needing review. If timestamps tie, annotate both.
   - Append the annotation under `## Details` on the chosen note(s):
     ```markdown
     Contradicted by [<other-slug>](<other-slug>.md): <brief description
     of the disagreement>. This is an annotation, not a resolution — review
     both claims and update as needed.
     ```

### 4. Stale / superseded claim detection

For recently modified concepts, check:

- Does the concept reference a source that has since been contradicted?
- Is the concept's `## Sources` section missing a newer source that covers
  the same ground?
- Has the field moved since the concept was last updated (check `updated`
  timestamp against current date)?

**Distinguish conceptual agreement from obsolete implementation detail.** A
concept that says "use technique X" may still be directionally correct even
if the specific version, API, or tool it references is outdated. Annotate
the implementation detail as stale, not the entire concept.

When assessing staleness:

1. Compare `updated` timestamps across related concepts — if sibling
   concepts in the same MOC were updated much more recently, the older one
   may be lagging.
2. If the concept links to a source note, check the source's `created`
   timestamp. A concept updated after its source is current; a concept
   whose source was created long after the concept was last touched may
   need reconciliation.
3. State your confidence and evidence:
   - **High confidence**: explicit version mismatch, deprecated API name,
     contradicted by a newer source note in the vault.
   - **Medium confidence**: timestamp gap >6 months, field known to move
     fast, no newer source linked.
   - **Low confidence**: general suspicion based on topic volatility.

Append a note rather than rewriting:

```markdown
**Stale?** Last updated <date>. Confidence: <high|medium|low>.
<Evidence: e.g., "Source X (created 2025-03) predates source Y (created
2026-01) which covers the same ground." or "API v2 referenced; v3
released 2026-04.">
Consider reviewing against <newer source or web search>.
```

Do not rewrite the original claim — annotate it. The original is
provenance; the annotation is the agent's evaluation.

### 5. Missing concept detection

While reading concept bodies, watch for:

- **Named ideas without their own note** — a concept body mentions a
  technique, pattern, or framework by name that has no corresponding note
  in the vault. These are data gaps.
- **Lifecycle holes** — concepts that reference a lifecycle (e.g., "after
  deployment, do X") where the later stages lack their own notes. Prioritize
  these over cosmetic gaps — they represent missing knowledge in a workflow
  chain.

For missing concepts:

1. `query_knowledge` to confirm absence.
2. If the idea is worth capturing, create a stub concept note with:
   - `tags` including `stub`.
   - Body starting with `**Stub note — needs enrichment.**` followed by a
     one-sentence description extracted from the mentioning note.
   - Wire it to the appropriate MOC.
   - Only create a stub if you can write a meaningful one-sentence summary.
     If not, surface the gap as a suggestion instead.

For missing cross-references:

1. `read_concept` both notes before enriching — searching is not reading.
2. Add a directional explanation under a `## Related` section in the note
   that would benefit from the link:
   ```markdown
   ## Related
   - [<other-title>](<other-slug>.md) — <one-line explanation of the
     connection and why this note benefits from the link>
   ```
3. Add the reciprocal link only when it adds genuine value — a note about
   "testing patterns" linking to "CI/CD pipelines" is useful both ways,
   but "testing patterns" linking to "Python syntax" does not need a
   backlink. Avoid dense all-to-all cross-linking.

### 6. Source completeness

When a concept makes factual claims, check whether its linked source notes
actually cover those claims:

1. Read the concept's `## Sources` section and any `source` frontmatter
   field.
2. For each linked source note, read its body to assess coverage:
   - **Complete snapshot** — the source note contains the full original
     article/thread. Claims are fully backed.
   - **Selected excerpts** — the source note contains excerpts, not the
     full text. Some claims may extrapolate beyond what was captured.
     Flag: "Concept claims X, but source contains only excerpts — original
     may cover more (or less)."
3. If a concept makes claims not backed by any linked source, report it:
   ```markdown
   **Unsourced claim:** "<claim>". No linked source covers this. Consider
   finding a primary source or marking as agent inference (synthesis note).
   ```
4. If the vault has no source note for a primary document that clearly
   exists (e.g., a referenced article URL with no corresponding source
   note), report it as a data gap.
5. **Never enrich `type: source` notes** — they are immutable. If a source
   note is incomplete, do not edit or re-paste into the same source note.
   Instead, create a new supplemental `type: source` note with a distinct
   slug and title (e.g., `<topic>-supplemental-source`) through the normal
   `query_knowledge` / `create_concept` flow. Call `query_knowledge` first
   to check for existing coverage — dedup applies to source notes too. Then
   link concepts to the new source. In read-only mode, recommend this
   approach in the report rather than executing it.

### 7. Data gap surfacing

Some gaps can't be filled from existing vault content — they need new
external knowledge. Track these as findings to present to the user:

- "Vault has no notes on <topic> despite multiple references to it."
- "Concept <X> would benefit from a source covering <specific angle>."
- "Consider searching for <topic> to fill this gap."

Do NOT create empty placeholder notes. If you can't write a meaningful
summary, surface the gap as a suggestion.

### 8. Report findings

Present a structured summary to the user:

```
## Health Check Results

### Lint (mechanical)
- Broken links: <count>
- Orphans: <count>
- WikiLinks: <count> (manual repair needed — see details)
- (all repaired / N need attention)

### Taxonomy issues
- Underpopulated MOCs: <slugs with ≤2 members>
- Misplaced concepts: <concept> in <MOC-A> but fits <MOC-B>
- (repaired with additive wiring / surfaced for authorization)

### Contradictions found
- <slug-A> vs <slug-B>: <brief description>
- (repaired with cross-annotations / surfaced for review)

### Stale / superseded claims
- <slug>: <reason + confidence level>
- (annotated / needs user input)

### Source completeness
- <slug>: <claim> not backed by linked sources
- <slug>: source note is excerpts-only, coverage uncertain
- (flagged / surfaced)

### Missing concepts
- <concept-name>: referenced in <slug>, no note exists
- (created stub / surfaced as suggestion)

### Missing cross-references
- <slug-A> → <slug-B>: <connection + directionality>
- (linked / surfaced)

### Data gaps (need external sources)
- <topic>: <why it matters>
```

## What NOT to do

- Do not delete or rewrite notes to "resolve" contradictions — annotate them.
- Do not create empty placeholder notes for data gaps — surface them.
- Do not skip `lint_graph` — mechanical checks are cheap and catch real bugs.
- Do not run this on every session — it's read-heavy and meant for periodic
  use, not continuous operation.
- Do not auto-fix everything silently — the user should see the vault's
  health state, not just have it patched behind their back.
- Do not enrich `type: source` notes — they are immutable.
- Do not claim `enrich_concept` can fix WikiLink syntax — it is append-only
  and cannot replace inline text. Surface WikiLinks as manual repairs.
- Do not add dense all-to-all cross-links — only reciprocal when useful.
- Do not create stubs without the `stub` tag and explicit stub marker.
- In read-only mode, do not call any mutating tools.

## Relationship to lint_graph

`lint_graph` is mechanical: broken links, orphans, frontmatter, WikiLinks.
This health check is semantic: contradictions, staleness, missing knowledge,
cross-references, source completeness. They complement each other. Always
run `lint_graph` first so the semantic pass operates on a structurally
clean vault.

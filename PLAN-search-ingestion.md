# Librarian: race fix + semantic search + agent guidance + repo ingestion

## Context

The Librarian MCP server works. But a real bug surfaced and three capabilities are wanted:

1. **Correctness bug (must fix first).** Two `create_concept` calls that wire into the same MOC do an unlocked read-modify-write of the MOC file (`root.md`): both read the same body at `vault.py:395`, each appends only its own member link, and the last `write_text` at `vault.py:441-444` clobbers the other's link. This was hit in practice — a MOC was dropped from Root's `## Members`. Project philosophy: "Invariants are server-enforced, never prompt-enforced" — so this is a **code fix**, not a skill telling agents "don't parallelize." A repo-ingestion workflow batches many concepts into one MOC and will hammer this race, so it is a prerequisite.

2. **Semantic search.** Currently pure-lexical (`search.py:68`, field-count scoring). Deliberate spec deferral (§6, decision-log #2), now overridden by the user. The `query_knowledge` contract is already backend-agnostic (`search.py:162-165` returns a stable 4-key dict), so the swap is clean. **Decision locked:** local hybrid via `fastembed` (ONNX, offline, no torch — fits the vault's zero-cloud/private posture). New dependency approved.

3. **Agent guidance + GitHub-repo ingestion.** User pastes many GitHub repos, wants them summarized/ingested correctly. **Decision locked:** pi drives the vault (and can load skills); Claude/codex read it to make plans. Guidance splits by job:
   - **Always-on (server-side): per-call contract + invariants.** FastMCP `instructions` + tool docstrings are in context on every tool call, unconditionally. "MOC must exist first," "enrich rejects `type: source`," "query before create." Docstrings win here because skills *can* fail to trigger and docstrings can't. Tight — contract only.
   - **On-demand (skills): heavy multi-step workflows.** Repo ingestion + health-check session, loaded only when relevant, so they don't bloat every call's context.

Outcome: batch ingestion is safe, search finds notes by meaning, every client gets consistent operating rules.

---

## Workstream A — Fix the MOC write race (prerequisite)

**Theory:** every mutating tool call must be a single atomic, ordered git commit (invariant 3). Concurrent mutations in the one server process currently interleave their read-modify-write of shared MOC files.

**Change:** serialize all vault mutations with a process-wide lock in `librarian/vault.py`.
- Add module-level `_MUTATION_LOCK = threading.Lock()` (stdlib).
- Wrap the full mutating region of `create_concept` (`vault.py:342-449`) and `enrich_concept` (`vault.py:489-546`) — from first read through `auto_commit` — in `with _MUTATION_LOCK:`. Each mutation reads-modifies-writes and commits before the next begins; no MOC member link is clobbered; git stays one-commit-per-mutation.
- Single global lock (personal vault, fast writes) — do not build per-file locking (YAGNI).

**Boundary:** `vault.py` only. No new dependency. Do not change tool signatures or return shapes.

**Not doing:** cross-process file locking (`fcntl`). Server is single-process (stdio, one client). Note this assumption in a code comment; revisit only if multi-process access appears.

---

## Workstream B — Semantic (hybrid) search via fastembed

**Theory:** `query_knowledge`'s contract is stable; only the ranking backend changes. Structured filters (`type`, `tags`) stay exact-match lexical; free-text relevance becomes embedding-based.

**Dependency:** add `fastembed` to `[project.dependencies]` in `pyproject.toml`. `numpy` arrives transitively (used for cosine). Default model `BAAI/bge-small-en-v1.5` (384-dim, ~130 MB, cached once). **First run downloads the model → one-time network; fully offline after.** Document this.

**New module `librarian/embed.py`** (keep package flat, one new file):
- `embed_text(text) -> vector` — wraps a lazily-instantiated fastembed model (load once, module-global).
- Index storage: sidecar `.librarian/index.json` in the vault, mapping `slug -> {hash, vector}`. `hash` = content hash of the note (frontmatter + body) for staleness detection.
- `ensure_indexed(vault)` — lazy build/refresh: embed any note whose hash is missing or changed; drop deleted slugs. Called at the start of a semantic query.
- `update_note(vault, slug)` — re-embed a single note; called from `create_concept`/`enrich_concept` after write (inside the lock — derived artifact).

**Rewrite `query_knowledge` (`search.py:68`):**
- Apply `type`/`tags` filters first (existing exact-match logic).
- Semantic score = cosine(query_vec, note_vec) over the filtered candidate set (brute-force numpy; hundreds–low-thousands of notes, instant).
- **Hybrid:** keep lexical field-match as a signal — combine (normalized cosine + small lexical boost for exact slug/title/tag hits) so exact-name lookups still rank top. Preserve deterministic tie-break (score desc, slug asc).
- **Return the identical 4-key dict** `{slug, title, description, snippet}` — callers unchanged. Reuse `_extract_snippet` as-is.

**Index hygiene:**
- `init_vault` (`vault.py:192`) adds `.librarian/` to the vault's `.gitignore` — embeddings are derived, churn heavily, must not pollute git history.
- If the index is missing/corrupt, rebuild lazily from notes — never fatal.

**Boundary — do NOT touch dedup.** `find_near_duplicates` (`vault.py:277`) stays lexical/Levenshtein. Semantic dedup is deferred (spec ties it to "when lexical dedup demonstrably fails").

---

## Workstream C — Always-on contract at runtime (server-side)

**Theory:** `instructions` + docstrings are the only guidance guaranteed in context on *every* tool call, for every client including pi. Skills can fail to trigger; this can't. Carries the load-bearing contract + invariants — and nothing heavier (workflows go in skills).

**Change `librarian/server.py`:**
- Expand `instructions` (`server.py:36-42`) into a tight preamble of the invariants an agent must respect on any call: query-before-create, MOCs must exist before wiring, `type: source` is immutable, sources kept as their own notes with concepts linking back. A few lines — not the spec, not a playbook.
- Tighten each tool docstring (`server.py:61-194`) so the contract + common failure modes are self-evident (`create_concept`: "MOC must already exist — create it first with type='moc'"; `enrich_concept`: "rejects type: source"; `read_concept`: "call before enrich").

**Boundary:** `server.py` docstrings/instructions only. No behavior change. Keep in sync with spec §4. Multi-step procedures excluded — they belong in skills.

---

## Workstream D — Repo skills (on-demand workflows; pi + Claude/codex)

Ship in a repo `skills/` directory (versions with the server, stays synced with spec). Each is `<name>/SKILL.md` with `name` + `description` YAML frontmatter, then a Markdown body. Hold the heavy multi-step procedures kept *out* of the always-on server text, loaded only when their `description` matches the task.

1. **`skills/ingest-github-repo/SKILL.md`** — the ingestion workflow. Given a repo URL or pasted content:
   - Fetch/read the repo (README + key docs/source).
   - Ensure the target MOC exists (create with `type='moc'` if not).
   - Create one `type: source` note holding the README/key excerpts + the repo URL (provenance; immutable).
   - Extract distilled `type: concept` notes, each linking back to the source in `## Sources`, wired to the MOC.
   - `query_knowledge` before every create (dedup → enrich existing instead of duplicating).
   - Flag contradictions per spec §4.
   - Note: sequential create no longer required for correctness (race fixed in A); batches still worth reviewing.
2. **`skills/vault-health-check/SKILL.md`** — packages spec §4b: contradiction/stale-claim/missing-note/missing-cross-ref hunting using `get_vault_seed`/`query_knowledge`/`read_concept`, repaired with `enrich_concept`/`create_concept`.

**Split reminder:** skills carry procedure (steps, judgment, examples). The invariants they rely on are ALSO in the server docstrings (C), so an agent that never triggers the skill still can't violate the contract. Skill = how to do it well; docstring = what you must never get wrong.

---

## Spec & docs updates (same session, keep source of truth honest)

- **spec.md §6**: move "Semantic / embedding search" out of *deferred* — now built (hybrid fastembed). Note dedup stays lexical.
- **spec.md §3**: update `query_knowledge` from "Lexical search" to hybrid semantic+lexical; keep the backend-agnostic contract note.
- **spec.md §7 decision log**: append a dated entry — semantic search adopted on user request, hybrid local fastembed, dedup unchanged.
- **AGENTS.md**: update hard-rule #1 (lexical→hybrid) and dependency list (add `fastembed`).
- **README.md**: note the new dep + one-time model download; mention `skills/`.

---

## Verification

Run **`pytest`** (repo check command) — existing suites in `tests/` must stay green after the search rewrite and lock changes.

New/updated tests:
- **Race (A):** spawn concurrent `create_concept` calls wiring into the same MOC (threads); assert every member link survives in the MOC body and git log shows one commit per create. Regression test for the clobber.
- **Semantic (B):** temp vault → create notes with distinct meanings → `query_knowledge` with a paraphrase (no shared keywords) returns the semantically-closest note above unrelated ones. Assert the return dict is exactly `{slug,title,description,snippet}`. Assert `type`/`tags` filters still constrain. Assert index rebuilds when deleted.
- **Index hygiene:** `.librarian/` is gitignored; `git status` clean after a query.

End-to-end (spec's integration flow, via MCP tools on a temp vault): init → create MOC → create concept → enrich → semantic query hits it → lint clean → `git log` = one commit per mutation.

**Caveat:** semantic tests need the fastembed model cached (one-time download). Gate model-dependent tests to skip cleanly if offline, so the suite stays runnable without network.

---

## Execution order

1. **A** (race fix + regression test) — unblocks safe batching, smallest change.
2. **B** (semantic search + tests + deps) — largest; behind the stable contract.
3. **C** (server instructions/docstrings) — cheap, high leverage for pi.
4. **D** (skills) — depends on final tool behavior from A/B.
5. Spec/docs sync alongside each workstream.

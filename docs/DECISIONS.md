# Open design decisions (recorded 2026-10-07)

Four product decisions with real tradeoffs, carried over when the working
documents were retired. Each is **open** — no selection has been made. Decide
before the relevant feature is finalized; until then the current behavior stands.

## B-04 — Local runner scheduling

One llama-server switches models under a lock while generation HTTP runs outside
that lock. Changing models can interrupt a request; status/stop may wait through
startup. A runner lease and queue fit the 8 GB floor but add waiting/reloads.
Concurrent runners improve overlap but require RAM limits and eviction.
**Recommendation:** one runner with foreground priority, optional concurrency later.
Before selecting cancellation/shutdown behavior, reproduce competing
foreground/background calls and stop-during-load. No scheduler is implemented yet.

## B-05 — Office pairing and integration authority

Native export selection is decided: the shell opens Save, confirms replacement and
writes the selected file. The backend rejects caller-supplied write paths and
provides rendered cited bytes; browser development exports use exclusively reserved
names in the configured export folder.

**Open:** authenticated one-time Office pairing and grants for opening selected
Office documents. Custom local/LAN model URLs and opening chosen Office files are
intended capabilities. Optional Office authentication exists; a launch token does
not promise isolation from every program running as the same OS user. Choose an
Office pairing policy.

## B-14 — Backup fidelity

Full/partial/heavy tiers currently choose retained categories; ZIP compression
preserves retained content exactly. Willingness to lose detail in reduced tiers is
already authorized. **Open:** which source representations may lose detail while
exact passages/locators remain recoverable. Lossy downsampling can discard visual
evidence; compressing memory into summaries can discard history. No lossy source
rewriting has been added.

## C-63 — Cloud budget semantics

Budget checks are currently a soft stop between requests, not reservations:
concurrent in-flight calls can overshoot the remaining allowance. Usage includes
empty, truncated and reasoning-retry responses; local traffic is classified
separately. Missing-usage reporting is fixed in code (migration 022); historical
rows cannot be retrospectively verified without independent provider evidence.

**Open:** whether a hard ceiling is required. A hard cap needs token reservations
and rules for missing/late provider usage (added cost/queuing). Do not describe the
present soft stop as a strict spending cap.

## B-15 - Retrieval cutoff: top-k vs score floor (resolved 2026-11-28)

Retrieval now merges every seam through one step and can rerank in two modes
(`[rerank] mode` in `configs/retrieval.toml`). `top_k` (the shipped default)
keeps the fused order trimmed to `generation_k`, with a minimum of one slot per
contributing source. `score` scores the whole wide pool with the cross-encoder
and keeps what clears an absolute floor `min_score` and a relative floor
`max_drop` below the best, capped at `generation_k`, so a query the material cannot answer can return
nothing instead of the least-bad passages. Explicit-address routing pins a named
label ("Table 2.2") and filters a named week to its source regardless of mode.

**Open:** which mode ships by default, and the floor values. A fixed-count cut
cannot express "nothing here is relevant", which is what the round-5 false
refusals (STK-025/044, STK-039) need; but a floor that is too high turns real
answers into refusals. The plan (`docs/plan-score-retrieval.md`) requires the
floor to be calibrated on the user's own course with
`scripts/calibrate_rerank.py` and the answer-level tester before the default
changes. Until then `score` is opt-in and `top_k` stays the fallback.

**Decision:** `score` now ships by default, with `min_score = -8.07` and
`max_drop = 0.5`. Calibration used a real POLS 347 course (six indexed
sources, 682 chunks) and 13 hand-labelled cases: 10 grounded questions and
three probes the material cannot answer. On the same cases, `score` beat
`top_k` on precision (0.06 vs 0.02), MRR (0.63 vs 0.53) and mean source share
(0.91 vs 0.68), with recall unchanged at 1.00 and empty-probe accuracy 1.00.
The numbers are recorded in `configs/retrieval.toml`; re-run
`scripts/calibrate_rerank.py` if the course material or reranker changes.

# Dual edition (recorded 2026-11-29)

Open sub-decisions from `docs/plan-dual-edition.md`. Settled there: synced
accounts across desktop and web; own keys or platform credits on desktop; a
public MIT monorepo; separate frontends over shared packages; tiers that
meter only what costs the project money.

## DE-01 — Tier numbers

The old `configs/tiers.toml` (hosted-main) set free/paid weekly token budgets
of 100k/2M, cloud storage caps of 100 MB/1 GB per course and 1 GB/10 GB
total, and routed every task to `mimo-v2.6-*` models. Those numbers predate
the platform credits.

**Decision (2026-11-29):** free accounts start with a deliberately small
token budget, and the numbers are tuned from observed usage, not set up
front. The cost ledger (phase 4) is what makes that possible: per-task and
per-tier spend is inspectable from the first real users. **Still open:** the
starting values, paid budgets, cloud storage caps and the global
circuit-breaker ceiling. Set the global ceiling and the provider-console
limits conservatively before launch; loosening a limit is safe, tightening
one after users rely on it is not.

**Evidence (hosted walkthrough, 2026-11-27):** with the old 100k budgets,
a 10-PDF course used up the ingestion pool after 9 sources (one 11-page OCR
≈ 38k tokens), and a tutor answer cost ≈ 8.7k tokens, so 100k a week ≈ 11
questions. "Small" has to still allow one real course to be indexed and a
useful number of questions. Retrieved context is the lever: answers are
mostly context tokens.

## DE-02 — One embedding model across editions

If desktop and web embed with the same model, desktop's free local
embeddings sync up as write-once data and the server only embeds sources
uploaded on web. If they differ, the server must re-embed every synced
course, which costs API tokens or dyno RAM. Running the desktop ONNX model on
the server needs a worker with enough memory. An API embedder (Mistral) on
web means desktop must call it too, losing the in-process, nothing-leaves-
the-machine property of `embed_*`. **Open:** which model is shared, or
whether to accept server re-embedding. Decide in phase 3, measured against
dyno memory and per-token embedding cost.

**V1 default (2026-11-29):** both editions use the desktop's ONNX model, so
embeddings sync as write-once data. Revisit at deploy against real dyno
memory.

## DE-03 — Postgres query strategy

Queries are raw SQL in `common/queries/*.sql` with SQLite-specific pieces
(strftime defaults, FTS5, JSON functions, BLOB vectors). Options: per-dialect
override files for the queries that differ, or a query builder for the
whole layer. **Recommendation:** measure how many queries actually diverge
before choosing. Overrides keep the no-ORM convention if the count is
small.

**V1 default (2026-11-29):** per-dialect overrides in
`common/queries/postgres/`. If roughly a quarter or more of the named
queries need one, stop and decide again before going further.

**Measured and applied (phase 3, 2026-11-29):** of 335 named queries, 64%
were portable as-is. 21% became portable through Postgres compatibility
functions (`current_owner`, `now_utc`, `instr`, a `nocase` collation, an
id-list `json_each`), and 14% looked SQLite-only. A translator idiom pass
(the timestamp expression, `IS`, `INSERT OR IGNORE`, `group_concat`, the
`window` alias, typed flags and NULL tests) absorbed most of those. In the
end only **9 blocks in 6 override files** were needed: full-text search,
JSON manipulation, fingerprints. That's far below the threshold, so no query
builder is needed.

## DE-04 — Default for per-course cloud sync

Each course is cloud-synced or local-only. Defaulting to on is convenient
and matches "one account". Defaulting to off keeps the local-first promise:
nothing leaves the machine unless the user asks. **Open:** the default for
new courses, and whether existing courses are offered for sync at first
sign-in.

**V1 default (2026-11-29):** off for every course, with a one-time offer
at first sign-in to choose which existing courses to sync.

**V1 as built (phase 7):** the offer is a one-time note on Settings →
Stacks account above the course list. A course arriving from the hub is
cloud-synced by definition. Two simplifications against the plan's conflict
rules, to revisit after V1:
- last-writer-wins is per **row**, not per field, because the change log
  records which row changed, not which column;
- the clock is the device's wall-clock change time with the device id as a
  tie-break, not a true hybrid logical clock, so a device whose clock is
  far off can win or lose ties it shouldn't.

Also, account-level assistant threads and core-method observations stay on
the device: the per-course toggle can't scope them.

## DE-05 — Web rendering and hosting shape

**Recommendation:** a static SvelteKit SPA served same-origin by the API
dyno. That means simpler cookies and CSRF, no CORS, and one dyno. SSR adds a
Node dyno and is worth it only for public pages that need to be indexed.
**V1 default (2026-11-29):** the recommendation. The web API process
serves the static build at `/` and the API at `/api`.

## DE-06 — Object storage provider

Raw files and exports need S3-compatible storage. Egress matters because sync
downloads files to other devices. **Open:** provider, chosen on storage price,
egress price, available student credits and signed-URL support. Decide
before phase 6.

**V1 default (2026-11-29):** none needed. V1 uses a filesystem adapter
behind the same blob-storage port.

# Plan: two editions over one core (2026-11-29)

**Execution:** V1 (phases 0–5b and 7, running locally; deploy and
billing come after) is specified task by task in `docs/plan-v1-goal.md`,
which goal mode runs one phase at a time.

**Status:** active plan. Per the documentation lifecycle in `AGENTS.md`, this
file is temporary. As each phase lands, its lasting contracts move into
`system.md` (behavior), `project.md` (scope), `AGENTS.md` (rules) and
`notes.md` (decisions/lessons), and the phase is removed from here. Open
sub-decisions live in `DECISIONS.md` as DE-01 to DE-06.

## Why

Stacks has been a local-first desktop tool since the 2026-09-25 split. Two
things changed: GitHub Education gives us hosting credits (Heroku), and we
have Claude and Mistral API credits, so the platform can now pay for model
calls itself. That makes a **hosted web app** possible alongside the
**desktop app**, as one product: one account, data synced between them.

## Decisions taken

| # | Decision | Consequence |
|---|---|---|
| 1 | Desktop and web share **one account with synced data** | hub-and-spoke sync; tenancy across the whole schema |
| 2 | A signed-in desktop user picks **own keys or platform credits**, per task class | platform credits are a provider preset backed by a metered server proxy |
| 3 | Everything lives in the **public Stacks monorepo, MIT** | security comes from design, never from hidden code; self-hosting is welcome |
| 4 | **Separate frontends** (desktop, web) over shared packages | each app is designed around what its platform can do; rendering and UI pieces are written once |
| 5 | Tiers meter **only what costs the project money** | cloud and local storage are separate pools; local work and own-key calls are never counted |

## Starting point (measured 2026-11-29)

- `hosted-main` (c7cc08b) is the **ancestor** of Stacks `main`: Stacks is
  hosted plus 61 commits, minus auth, tiers, Postgres and enrollments. The web
  edition re-adds those onto current code. Reference material is on
  `hosted-main`: `src/backend/common/{auth,tiers,budget,login_throttle}.py`,
  `configs/{auth,tiers}.toml`, decision records 002 (auth boundary) and 004
  (tiers and spend control), via `git show hosted-main:<path>`.
- A cloud-only hosted branch is now local as `hosted-walkthrough-fixes`
  (2026-11-27: per-task Anthropic/Ollama routing, an ingestion deadlock fix,
  citation order, live-walkthrough findings). Review it in phase 0 for fixes
  that still apply.
- The schema is **single-tenant**: no `user_id`/`owner_id` anywhere in
  `src/backend/common`.
- Primary keys are **UUIDs** almost everywhere, which is good for sync. The
  exception is `chunks.chunk_rowid`, the FTS5 key, which never syncs.
- Only `courses` has a soft delete (`deleted_at` + `purge_after`). Every other
  table hard-deletes with cascades. `updated_at` exists on only some tables.
- Model calls already go through one seam (`provider.generate`), with
  per-task-class connections made from presets (`common/providers.py`), a
  usage ledger, and an optional user token budget.
- Only 14 of about 124 frontend source files touch Tauri or native code.
  Components are about 10.7k lines and are mostly plain Svelte.

## Architecture

### Core and ports

The core subsystems (`ingest`, `rag`, `retrieval`, `graph`, `artifacts`,
`student_model`, `tutor`, `assistant`, `memory`, `evals`) never know which
edition is running. They depend on ports; each edition supplies adapters.

| Port | Desktop adapter | Web adapter |
|---|---|---|
| **Identity** → `Actor` | per-launch app token (`api/deps.py`); one local owner | session login → account owner |
| **Secrets** | OS keyring (`common/secrets.py`) | env/config vars for platform keys; user keys encrypted at rest |
| **Database** | SQLite (`common/db.py`) | Postgres |
| **Blob storage** | data folder on disk | S3-compatible object storage, content-hashed |
| **Jobs** | in-process worker started in the lifespan | worker dyno + Postgres-backed queue |
| **Cost meter** | no-op for local and own-key work | cost ledger + tier budgets + global breaker |
| **Edition manifest** | mounts desktop routers | mounts web routers |

The edition manifest decides **by construction** which routers exist. A
desktop-only router is never imported by the web app, so no flag can
accidentally enable it.

**Desktop-only:** Office add-in (`office_addin`, `src/office-addin`),
browser service (`browser`), local runtime (`runtime`), GPU encoders,
local-path backups and native export, and Canvas session sync (school
tokens are blocked, so Canvas is read through the user's own session).
Canvas data the desktop has read can still sync up as a one-way mirror.

### Sync

Hub and spoke. The web Postgres database is the hub and orders all changes.
Each desktop is a spoke that keeps its **full local SQLite copy**, so it
works offline.

- **Change capture:** each write to a synced table appends to a local
  `change_log` (row id, table, op, hybrid logical clock, device). SQLite
  triggers fill it, so repository code doesn't have to remember to.
- **Protocol:** push local changes since the last acknowledged cursor, then
  pull changes from other devices since the server cursor. The server assigns
  the sequence numbers.
- **Server authority:** every pushed change is checked for ownership of
  every row id it touches. The whole batch is rejected if any check fails
  (security rule 14).
- **Per-course cloud toggle:** a course is either cloud-synced or
  local-only. Hitting the cloud storage cap leaves new courses local-only. It
  never blocks local work or deletes anything. Default: DE-04.
- **Desktop sign-in:** browser-based login; the refresh token lives in the
  OS keyring. An unlinked install has a local owner UUID. On first link it
  becomes the new account's id, or gets rewritten to an existing account's.

Data classes (confirmed table by table in phase 2, 2026-11-29, against all
47 tables of the schema at migration 035):

| Class | Tables | Sync rule |
|---|---|---|
| **Authored state** | courses, sources (metadata), artifacts, artifact_versions, conversations, messages, **retrieval_traces**, citation_snapshots, assistant_threads, assistant_messages, assistant_notes, assistant_course_chats, work_sessions, work_turns, work_documents, flashcard_reviews, learning_observations, learning_misconceptions, learning_teaching_events, learning_experiments, practice_suites, practice_runs, practice_assessments, practice_feedback, practice_help, probe_sessions, assessments, course_memories, core_method_observations, source_weeks | always sync |
| **Expensive derived, write-once** | chunks, chunk_locators, locators, passage_containers, passage_windows, chunk_embeddings (one embedding model across editions, DE-02), source_indexes, ocr_checkpoints | sync once per source version; never edited, so no conflicts; avoids paying for OCR/extraction twice |
| **Cheap derived, rebuilt** | answer_cache, graph_edges, the FTS5 index | never synced; each side rebuilds |
| **Device-local** | app_settings, schema_migrations, ingestion_runs, ingestion_stage_runs, ingestion_history, pending_ingestion, usage_ledger (the desktop's own ledger; the server keeps the cost ledger), keys, Office/browser/runtime state | never leaves the device |
| **External mirror** | canvas_courses, canvas_items | desktop writes, cloud reads |

Correction from the first pass: **retrieval_traces is authored state**, not
rebuilt. `messages.trace_id` references it and a saved answer's citations
are read from its `retrieved_chunk_ids`, so a chat synced without its
traces would lose its sources on the other device.

Every table except `app_settings` and `schema_migrations` carries an
`owner_id` (device-local and rebuilt tables included, so row-level security
covers them on web). Only the authored, write-once and mirror classes feed
the change log and tombstones.

Raw files are stored once per content hash in object storage.

Conflict rules:
- **Append-only rows** (messages, turns, reviews, observations) merge as a
  union. They can't conflict.
- **Versioned records** (artifacts) get a new version on every edit. Two
  concurrent heads are both kept: the newest is shown, the older stays
  reachable. Nothing is silently lost.
- **Editable scalar fields** (names, settings) use last-writer-wins per field,
  ordered by the hybrid logical clock.
- **Deletes** become tombstones. A course follows trash semantics
  (`deleted_at`/`purge_after`) on both sides, which keeps golden rule 6
  (destruction leaves a distilled record).

### Model calls: own key or platform credits

Platform credits become a **"Stacks account" provider preset** in the
existing connection system. Its endpoint is the server proxy, and its
credential is the account token from the keyring. Users can mix sources per
task class (for example their own Ollama for OCR, platform credits for
tutoring). Desktop embeddings stay in-process in every mode. Only generation
prompts leave the machine.

The proxy:
- speaks **OpenAI-compatible chat completions**, so desktop's existing
  `_call_provider` path works unchanged. The server translates to
  Anthropic or Mistral and streams the response back;
- **chooses the model server-side by tier.** The client names only the task
  (the `KNOWN_GENERATION_TASKS` vocabulary from decision 004);
- enforces a task allowlist, output caps per task, rate limits per account and
  per IP, a budget check before the call and a ledger row after;
- returns a budget-exhausted response that the existing 429 fallback in
  `generate` turns into own-key or local-model fallback;
- carries a `disclosure` on its preset: in this mode prompts pass through
  Stacks servers to Anthropic/Mistral.

The web edition's own `generate` uses the same tier-routing table, so there
is one routing source.

### Cost-based tiers

| Cost center | Costs us when | Metered by |
|---|---|---|
| Platform model calls | web generation; desktop on Stacks credits | weekly token budget per tier |
| Cloud storage | synced or web-uploaded files + their rows and indexes | cloud storage caps per tier (per course, total) |
| Server ingestion | sources uploaded on web (OCR, extraction, embedding) | ingestion budget per tier |
| Egress | sync downloads to another device | rate limits; storage provider choice (DE-06) |
| Email | verification and reset mail | throttle per account and IP |
| **Never counted** | local storage, local models/encoders, own-key calls from desktop | — |

- **Global circuit breaker:** a platform-wide spend ceiling per day/week.
  When it's reached, platform-credit calls pause for everyone; own-key and
  local work continue. Per-user budgets alone can't protect a finite credit
  pool from many free signups.
- **No platform spend before email verification.**
- **Hard backstop:** spend limits set in the Anthropic and Mistral consoles,
  below the remaining credit. This also settles C-63 for the platform: the
  request-level check stays a soft stop, and the provider limit is the hard
  ceiling.
- **Carried over from decision 004:** an append-only ledger, generalized to
  a **cost ledger** with token, storage-byte and ingestion rows; budget checked
  before and recorded after; tier verified from the account, never from the
  client; 60-day downgrade grace; archive-first removal.
- **Changed:** models re-mapped from `mimo-v2.6-*` to Claude/Mistral; storage
  caps apply to the cloud pool only; numbers set from real credit amounts
  (DE-01).

### Frontends

```
apps/
  desktop/       today's src/frontend: Tauri, adapter-static, desktop routes, native features
  web/           new SvelteKit app: auth, account/plan, web navigation and capabilities
packages/
  ui/            presentational components + design tokens (app.css)
  content/       markdown/KaTeX/dompurify rendering, TipTap editor config
  api-client/    openapi-fetch wrapper; each app plugs in its own auth
```

- npm workspaces with a root `package.json`.
- `packages/*` may not import `@tauri-apps/*` or app-specific modules. This
  is enforced by a lint rule, not by convention.
- One OpenAPI schema per edition, generated from each edition's FastAPI app.
  The types stop the web app from calling desktop-only endpoints.
- Shared `content` rendering is the single sanitizer for model output
  (security rule 10).
- Web hosting: DE-05 (recommended: static SPA served same-origin by the API
  dyno).

### Target backend layout

Core packages keep their paths (`src/backend/<subsystem>`), so `src.backend.*`
imports don't churn. New code goes into:

```
src/backend/ports/              Actor, SecretStore, Database, BlobStore, JobRunner, CostMeter
src/backend/editions/desktop/   desktop adapters + manifest (later: office_addin, browser, runtime move here)
src/backend/editions/web/       auth, tiers, cost ledger, proxy, sync hub, Postgres, blob store, worker entrypoint
```

## Security rules

The repo is public, so security has to come from the design. Each rule names
the phase that adds it.

**Repo**
1. No secrets in code. Config comes from env/config vars. In production the
   app refuses to boot when a secret is missing or still a dev default
   (hosted's `config.py` already did this for the JWT secret). *Phase 0, and
   every phase after.*
2. gitleaks in CI and as a pre-commit hook; Dependabot security updates on
   (currently off); `SECURITY.md` with GitHub private vulnerability
   reporting. Push protection is already on. *Phase 0.*
3. No real course material or student data in the repo. `.gitignore` already
   covers `example_test_mat/` and `images/`; eval fixtures stay synthetic.
   *Ongoing.*
4. Third-party GitHub Actions pinned to commit SHAs (`dtolnay/…`,
   `Swatinem/…`); never `pull_request_target`; workflows keep
   `contents: read` by default (already true). *Phase 0.*

**Web runtime**
5. **Tenant isolation, two layers.** *Application:* the request's `Actor`
   is bound for the whole request, and each connection exposes it to SQL as
   `current_owner()`. Every route resolves its aggregate root (course,
   assistant thread, note) through an owner-checked lookup before touching
   children, and every query that spans roots (course lists, trash, search,
   overview, deadlines, study queue, threads, notes, memories) filters by
   `owner_id = current_owner()`. New rows get their owner from the same
   function, so no insert can omit it. *Database:* Postgres row-level
   security with `FORCE`, keyed on the same `current_owner()`. A
   cross-tenant suite generated from the app's route list signs in as B and
   calls every route with A's ids. *Phases 2–3.* (Decided 2026-11-29 in
   place of "repositories take an Actor": threading an `Actor` parameter
   through about 165 routes' call chains would add a parameter no layer
   checks, while root checks plus a generated route-by-route test plus RLS
   enforce the same guarantee at the points that can actually be bypassed.)
6. Another owner's resource returns 404, never 403. *Phase 2.*
7. **Auth:** scrypt password hashing (standard library, memory-hard; chosen
   over bcrypt in phase 4 to avoid a dependency), login throttling, email
   verification, short-lived access + rotating refresh tokens (opaque random
   tokens stored as hashes rather than JWTs, so revocation is a delete and
   there is no signing secret), revocation on password change. Web uses
   HttpOnly/Secure/SameSite cookies with CSRF protection; desktop uses a
   bearer token in the keyring. *Phase 4.*
8. Desktop-only routers never mount on web (edition manifest). No server code
   fetches arbitrary user-supplied URLs (SSRF). *Phases 1 and 6.*
9. **Uploads:** size caps checked before reading; type detected from content,
   not the extension; parsing in the worker with timeouts and memory limits;
   files served via short-lived signed URLs, never inline from the app
   origin. *Phase 6.*
10. **LLM:** model output is untrusted and sanitized in `packages/content`.
    Uploaded text stays fenced (`prompt_registry.grounded_prompt`). On web,
    every assistant tool is scoped to the actor and none can reach the
    network. *Phases 4–5.*
11. **Proxy:** task allowlist, server-chosen models, output caps, budget
    before / ledger after, rate limits per account and IP. *Phase 4.*
12. **Platform keys:** separate dev/staging/prod keys, each with hard spend
    limits in the provider console. *Phase 6.*
13. **User keys on web:** encrypted at rest with a master key from env
    (`cryptography`); write-only from the client (last four characters
    shown). *Phase 4.*
14. **Sync:** the server checks ownership of every row id in every pushed
    change and rejects the whole batch on any failure. *Phase 7.*
15. **Logs:** no prompts, course text, keys or tokens; scrubbing on by
    default. *Phase 4.*

## Phases

Desktop keeps shipping throughout. Each phase ends with green tests, lint,
typecheck and the stated evidence.

**Delivery:** GitHub Actions minutes are nearly used up, so all phases land
as **one pull request at the end**, on `phase0/land-pending-work`. Until
then every check runs locally (pytest, ruff, mypy, svelte-check, npm test).
Pushing the branch is free, because CI only runs on pull requests and pushes
to `main`. Where a phase says "CI is green", read it as "the local checks
pass". New CI jobs (gitleaks, the Postgres matrix) are written in phase 0
and phase 3, but they first run on the final PR.

0. **Foundation.** Commit and push current work. Rules 1–4. Move
   `src/frontend` → `apps/desktop` under npm workspaces (Tauri paths,
   `scripts/build_desktop.py`, all three workflows). Tag `hosted-main` as an
   archive. Review `hosted-walkthrough-fixes`. Update `AGENTS.md` and
   `project.md` to describe two editions.
   *Done when:* desktop installers build and CI is green from the new layout.
1. **Ports in place, desktop adapters only.** Introduce the ports and the
   edition manifest; route existing code through them.
   *Done when:* no behavior change, and a check script shows core packages
   import no `keyring`, `sqlite3` or data-folder paths directly.
2. **Tenancy and sync metadata.** One migration pass adds `owner_id` (on
   every synced row, for row-level security and ownership checks), clocks,
   tombstones and `change_log` triggers. Repositories take an `Actor`.
   Confirm the data-class table above per table.
   *Done when:* a two-owner cross-tenant suite passes on SQLite.
3. **Postgres adapter.** Dialect strategy (DE-03); FTS5 → `tsvector`;
   embeddings → pgvector (check Heroku plan support); embedding parity
   decision (DE-02). CI runs the suite on SQLite and Postgres.
   *Done when:* the full suite passes on both.
4. **Web identity, cost metering, proxy.** Port auth from `hosted-main`
   (decision 002, login throttle, email verification). Cost ledger, tiers
   re-mapped (DE-01), global breaker, proxy endpoint. Rules 7, 10, 11, 13, 15.
   *Done when:* the security tests for those rules pass, and a budget-
   exhausted proxy call falls back on desktop.
5. **Frontends.**
   **5a** Extract `packages/ui`, `content`, `api-client` from the desktop
   app, with the import ban in place.
   *Done when:* the desktop app is unchanged and `npm run check`/tests pass.
   **5b** Build `apps/web`: auth routes, account/plan, course and study
   screens from the packages.
6. **Deploy.** Heroku web + worker dynos, Heroku Postgres, object storage
   (DE-06), staging and production config vars, provider spend limits.
   Rules 8, 9, 12.
   *Done when:* a live student walkthrough on staging passes and uploads parse
   only in the worker.
7. **Desktop sign-in and sync.** Browser login, keyring refresh token, local
   owner linking, per-course cloud toggle, push/pull, the "Stacks account"
   preset. Rule 14.
   *Done when:* two devices edit offline and converge, and a crafted
   cross-account push is rejected.
8. **Billing.** Stripe drives the subscription state machine from decision
   004. Later, once the free tier has real usage data.

## Open decisions

Recorded in `DECISIONS.md`:
- DE-01 tier numbers
- DE-02 one embedding model across editions
- DE-03 Postgres query strategy
- DE-04 default for per-course cloud sync
- DE-05 web rendering and hosting shape
- DE-06 object storage provider

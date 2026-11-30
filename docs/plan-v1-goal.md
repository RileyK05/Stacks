# V1 goal spec: two editions, one account (2026-11-29)

**Status:** active. This is the executable companion to
`docs/plan-dual-edition.md` (the why, the architecture and the security
rules). Goal mode runs it one phase at a time. Temporary per the
documentation lifecycle in `AGENTS.md`: when V1 is done, the lasting
contracts are already in the durable docs (each phase moves its own) and this
file is deleted.

## V1 definition

**V1 is done when**, on this machine, with no paid service and no real
credential:

1. The **desktop app** (Tauri) works as it does today. Nothing a current
   user relies on is broken or slower.
2. A **web app** served locally (`http://localhost:<port>`, same origin as
   its API) lets someone register, verify email (link printed to the log),
   sign in, create a course, upload a source, study it, and see usage and
   plan limits.
3. A desktop install can **sign in to that web account**. Courses the user
   marks for cloud sync appear on web; edits on either side converge,
   including after both sides worked offline.
4. Platform-credit calls are **metered** (cost ledger, tier budget, global
   circuit breaker). Own-key and local work is never counted.
5. Every security rule from `plan-dual-edition.md` that belongs to phases
   0–5 and 7 has a test.
6. All local checks pass (below), and every phase is committed on
   `phase0/land-pending-work`.

**Out of V1:** phase 6 (Heroku deploy, object storage, real email, provider
console limits) and phase 8 (billing). V1 runs against **local stand-ins**
behind the same ports:

| Port | V1 stand-in | Replaced at deploy |
|---|---|---|
| Database (web) | local PostgreSQL 18 (Windows service, already running) | Heroku Postgres |
| Blob storage | filesystem adapter under the web data dir | S3-compatible storage (DE-06) |
| Email | console sender: logs the link, sends nothing | an email provider |
| Model calls | fake providers in tests; the user's own dev keys from `.env` for manual runs | platform keys with console spend limits |
| Vector search (Postgres) | `bytea` vectors, searched in Python like SQLite today | pgvector, if dyno memory allows |

## Defaults that unblock the run

Recorded as V1 defaults in `DECISIONS.md`. Each can be revisited after V1.

- **DE-01:** small placeholder budgets in `configs/tiers.toml`, every value
  commented `# placeholder until real usage (DE-01)`.
- **DE-02:** both editions embed with the desktop's ONNX model, so
  embeddings sync as write-once data.
- **DE-03:** per-dialect override files under `common/queries/postgres/`.
  Measure first. If roughly a quarter or more of the named queries need an
  override, stop and ask before choosing a query builder.
- **DE-04:** cloud sync is **off** by default per course, offered once at
  first sign-in.
- **DE-05:** the web app is a static SvelteKit build served by the web API
  process at `/`, with the API at `/api`.
- **DE-06:** deferred. V1 uses the filesystem adapter.

## The loop, for every phase

1. **Read** this spec's phase section, the matching part of
   `plan-dual-edition.md`, `docs/AGENTS.md`, and the code it touches.
2. **Build** the phase's tasks in order.
3. **Test:** write the phase's tests, then run every local check:
   ```
   .venv/Scripts/python -m pytest
   .venv/Scripts/python -m ruff check .
   .venv/Scripts/python -m ruff format --check src/backend scripts tests
   .venv/Scripts/python -m mypy src
   (frontend dirs) npm run check && npm test   # regenerate API types first
   .venv/Scripts/python -m scripts.scan_secrets  # from phase 0 on
   .venv/Scripts/python -m scripts.check_core_imports  # from phase 1 on
   ```
   From phase 3 on, pytest also runs the Postgres suite when
   `STACKS_TEST_PG_DSN` is set. It must be set from phase 3.
4. **Commit** in logical commits (repo style, with the `Co-Authored-By`
   trailer), then **push the branch** (free: CI only runs on PRs and pushes
   to `main`). Move the phase's lasting contracts into `system.md` /
   `AGENTS.md` / `project.md` in the same commits. Mark the phase done in the
   progress table at the bottom of this file.
5. Report the phase in two or three lines, then start the next one.

A phase is done only when its **done-when** holds and every check is green.
If a check stays red after a few real attempts, stop (see stop rules).

## Stop and ask

Stop the run and ask the user when any of these happen. Never work around
them.

- Anything would **cost money**, need a **new account**, or need a **real
  secret** or password. This includes entering the Postgres password: the
  user puts the DSN in `.env`.
- Anything would **push to `main`, open a PR, re-run or dispatch a
  workflow**, or push to the `hosted` remote.
- **Deleting** branches, remotes, tags or user data, or any migration that
  drops or rewrites existing rows beyond what this spec describes.
- A **security rule** can't be met as written.
- A check stays **red** after a few genuine fix attempts.
- **Downloading** a tool or executable (gitleaks included). Adding a PyPI or
  npm dependency is fine: pin it in `constraints.txt` /
  `package-lock.json` and name it in the commit.
- A **scope or product question** this spec and the plan don't answer.
- A **model id** is needed that isn't already in `configs/models/` (never
  invent one).

## Real data is off-limits

The user's real data lives in two places:
- the installed app's `%LOCALAPPDATA%\io.github.rileyk05.stacks\`;
- the dev checkout's `data/` (`data/course_assistant.db`, about 38 MB of real
  courses).

Migrations are append-only and can't be rolled back. So the run **never**
starts the backend, the desktop app or a migration against either one. Every
run of the app or a migration (manual smoke checks included) uses a fresh
temporary data dir (`DATA_DIR` / `DATABASE_PATH` pointing under the
scratchpad or a temp folder). The test suite already uses fresh databases.
The hand-off report reminds the user to back up both locations before their
manual testing, which runs the new migrations on real data for the first
time.

## Local Postgres (phase 3 sets it up)

`.env` already holds superuser settings (`PG*`) for the local PostgreSQL 18
from the hosted era, and that server has an old `course_assistant` database
(47 tables, hosted schema). **Leave `course_assistant` untouched:** don't
read its rows, migrate it or drop it.

Phase 3's first task uses the existing `PG*` settings to create two
non-superuser roles and databases, `stacks_dev` and `stacks_test`, each owned
by its role. It generates their passwords, writes the DSNs to `.env` as
`STACKS_PG_DSN` and `STACKS_TEST_PG_DSN`, and never prints a password. The
app and tests then connect only through those roles. A superuser bypasses
row-level security, so tests run as `postgres` would prove nothing. If the
`PG*` settings don't connect, stop and ask.

---

## Phase 0: Foundation

Tasks:
1. `scripts/scan_secrets.py`: scans tracked and staged files (and optionally
   `git log -p` ranges) for secret-shaped strings, using the patterns from the
   2026-11-29 scan, and masks its output. Add a test with planted fake
   secrets.
2. `.gitleaks.toml` plus a `gitleaks` job in `ci.yml` (first runs on the final
   PR). `.github/dependabot.yml` for pip, npm, cargo and github-actions.
   `SECURITY.md` pointing to GitHub private vulnerability reporting. Turning
   that setting and Dependabot on is the user's job; list it in the
   phase report.
3. Pin third-party actions (`dtolnay/rust-toolchain`, `Swatinem/rust-cache`
   and any other non-`actions/*`) to commit SHAs, with the tag in a comment.
   Look SHAs up with `gh api`; nothing runs.
4. **npm workspaces:** root `package.json` with workspaces `apps/*`,
   `packages/*`. `git mv src/frontend apps/desktop`. Fix every path:
   `tauri.conf.json`, `scripts/build_desktop.py`, `scripts/` helpers,
   `run.bat` and `run.sh`, the three workflows, `AGENTS.md`, both READMEs,
   `.gitignore`. Finish with `git grep -n "src/frontend"`: only historical
   notes in `notes.md` may still match. Leave
   `src/office-addin` where it is.
5. Tag `archive/hosted-main` locally on `hosted-main`. Don't push it, and
   don't delete any branch or remote.
6. Review `hosted-walkthrough-fixes` (4 commits). For each fix, record in
   `notes.md` whether it already exists in Stacks, applies (port it, with a
   test), or is hosted-only.
7. Update `AGENTS.md` (Project paragraph, Structure, golden rule 4's wording
   for two editions) and `project.md` scope to describe the two editions.
   Keep the desktop's local-first promise intact.

**Done when:** all checks pass from the new layout; `npm run build` in
`apps/desktop` and `cargo check` in `apps/desktop/src-tauri` succeed;
`scan_secrets` is clean.

## Phase 1: Ports, desktop adapters only

Tasks:
1. `src/backend/ports/`: `Actor` (owner id, edition, how authenticated),
   `SecretStore`, `Database` (connection factory + dialect), `BlobStore`
   (put/get/delete by content hash; `url_for` returns a local path on
   desktop), `JobRunner`, `CostMeter` (`check` before / `record` after;
   desktop's is a no-op for local and own-key work), `EditionManifest`
   (routers + lifespan tasks).
2. `src/backend/editions/desktop/`: adapters wrapping `common/secrets.py`,
   `common/db.py`, the data folder, the in-process ingestion worker, and the
   existing usage ledger. A manifest that mounts exactly today's routers.
3. `main.py` builds the app from a manifest. The desktop manifest is the
   default, so `serve.py` and tests are unchanged.
4. Route core code through the ports: raw-file reads and writes go through
   `BlobStore`, secrets through `SecretStore`.
5. `scripts/check_core_imports.py` (plus a test): core packages (`ingest`,
   `rag`, `retrieval`, `graph`, `artifacts`, `student_model`, `tutor`,
   `assistant`, `memory`, `evals`) don't import `keyring`, `sqlite3`, or
   build data-folder paths directly.

**Done when:** no user-visible behavior change, the existing test suite
passes unmodified (only new tests added), and `check_core_imports` passes.

## Phase 2: Tenancy and sync metadata (SQLite)

Tasks:
1. Read every table and confirm or correct its sync class in
   `plan-dual-edition.md` (authored / write-once derived / rebuilt /
   device-local / external mirror). Commit that table first.
2. Migration `036_tenancy_and_sync.sql` (append-only, never edit earlier
   ones):
   - `owner_id` on every synced table, backfilled with a local owner UUID
     generated once and stored in `app_settings`;
   - `updated_at` + a hybrid-logical-clock column where editable;
   - a `tombstones` table;
   - a `change_log` filled by triggers on synced tables;
   - a device id.
   Existing data must survive. Write a test that migrates a populated
   pre-036 database and checks row counts and contents.
3. Ownership as in security rule 5 (plan-dual-edition.md):
   - an async request dependency binds the edition's `Actor` for the
     request;
   - each connection exposes it to SQL as `current_owner()`;
   - aggregate roots (course, assistant thread, note) are fetched only
     through owner-checked lookups (`require_course` and friends);
   - every cross-root query filters `owner_id = current_owner()`.
   Another owner's row reads as not found (404 at the API), never 403.
4. Hard deletes on synced tables write a tombstone. Course trash semantics
   are unchanged.
5. A **cross-tenant suite**: two owners in one SQLite test database. Owner B
   calls every API route with owner A's ids and gets 404; list routes never
   return A's rows. Generate the route list from the app, so a new route
   can't be missed.

**Done when:** the migration test, the cross-tenant suite and all existing
tests pass; desktop behaves the same.

## Phase 3: Postgres adapter

Tasks:
0. Create the `stacks_dev` / `stacks_test` roles and databases as described
   in "Local Postgres" above.
1. Add `psycopg[binary]`. A Postgres `Database` adapter with the same
   row decoding contract as `common/db.py` (UUID, aware UTC datetimes, JSON,
   dicts).
2. Postgres migrations under `common/migrations/postgres/`: a baseline equal
   to the SQLite schema at 036, plus row-level security policies keyed on
   `owner_id` (session setting set per request from the `Actor`). Every
   owner-scoped table gets `ENABLE` **and** `FORCE ROW LEVEL SECURITY`,
   because each role owns its database and table owners bypass policies
   without `FORCE`. The runner picks the set by dialect.
3. Measure query divergence and report the count (DE-03). Write overrides in
   `common/queries/postgres/` for those that differ. `queries.get` resolves
   dialect first. Keep each query's ordering contract. For example,
   `chunks_with_locators_by_ids` returns rows in `:chunk_ids` order (use
   `WITH ORDINALITY`), tested with more than ten ids.
3a. Lessons from the hosted deadlock: quota and lifecycle row locks use `FOR
   NO KEY UPDATE`, never `FOR UPDATE`, and no transaction stays open across a
   model call or parse.
4. FTS5 → `tsvector` + GIN for passage and discovery search. Vectors are
   stored as `bytea`, searched in Python exactly as on SQLite.
5. pytest runs the core repo, API, retrieval, cross-tenant and RLS suites
   on both dialects when `STACKS_TEST_PG_DSN` is set. Add an RLS test that
   bypasses the repository layer and still can't read another owner's rows.
6. A `postgres` job in `ci.yml` (first runs on the final PR).

**Done when:** every check passes on both dialects locally, and retrieval
eval results match within existing tolerances on both.

## Phase 4: Web identity, cost metering, model proxy

Port from `hosted-main` (`git show hosted-main:<path>`): `common/auth.py`,
`auth_config.py`, `login_throttle.py`, `users_repo.py`, `email_repo.py`,
`budget.py`, `tiers.py`, `configs/auth.toml`, `configs/tiers.toml`, decision
records 002 and 004. Adapt them to the ports; don't paste them back
wholesale.

Tasks:
1. `src/backend/editions/web/`: a manifest and entrypoint (`app.py` for the
   API + static web build, `worker.py` for jobs from a Postgres-backed
   queue). Desktop-only routers (Office, browser, runtime, local backups,
   native export, Canvas session) are not imported.
2. **Auth:** users, bcrypt, login throttle, email verification (console
   sender), password reset, short-lived access tokens + rotating refresh
   tokens, revocation on password change. Web: HttpOnly/Secure/SameSite
   cookies + CSRF token. Desktop: bearer tokens. In production the app
   refuses to boot with any missing or default secret.
3. **Cost ledger + tiers:** an append-only `cost_ledger` (tokens, storage
   bytes, ingestion) with a `course_label` snapshot. `configs/tiers.toml`
   gets free/paid, models chosen from existing `configs/models/` ids, cloud
   storage caps, the ingestion budget, and placeholder numbers (DE-01). Tier
   is always resolved from the account. No platform spend before email
   verification.
4. **Global circuit breaker:** a platform spend ceiling per day/week in
   config. Once reached, platform calls fail with a clear status; own-key
   calls still work.
5. **Proxy:** `POST /api/proxy/v1/chat/completions`, OpenAI-compatible. The
   request names a task from `KNOWN_GENERATION_TASKS`; the server picks the
   model by tier, enforces the allowlist, output caps per task, and rate
   limits per account and per IP, checks the budget before and records after,
   and streams the response. A budget-exhausted response is shaped so
   `provider.generate`'s existing fallback handles it.
6. **User keys on web:** encrypted at rest (`cryptography`, master key from
   the environment), write-only (last four characters shown).
7. **Logging:** a scrubbing filter. No prompts, course text, keys or tokens
   in logs; tested.
8. **Assistant on web:** tools scoped to the actor; no tool reaches the
   network. Tested.

**Done when:** tests cover security rules 6, 7, 10, 11, 13 and 15 and the
breaker, and a proxy call made with a fake provider is metered end to end.

## Phase 5a: Shared frontend packages

Tasks:
1. `packages/ui` (presentational components + design tokens from
   `app.css`), `packages/content` (markdown/KaTeX/dompurify rendering, TipTap
   config), `packages/api-client` (openapi-fetch wrapper with pluggable
   auth: app token or cookie+CSRF).
2. Move shareable code out of `apps/desktop` into them. The 14 native files
   (found 2026-11-29) stay in the app.
3. A check (script or lint rule, plus a test) that `packages/*` never import
   `@tauri-apps/*` or app-local `$lib` modules.

**Done when:** the desktop app looks and behaves the same; `npm run check`
and `npm test` pass in every workspace; the import check passes.

## Phase 5b: Web app

Tasks:
1. `apps/web`: SvelteKit with adapter-static. Its own routes, layout and
   navigation, designed for the browser (no Tauri, no native features).
2. Routes: register, verify, sign in, reset password; library; course
   (sources, multi-file upload, chat, artifacts, practice/study, progress);
   search;
   account (profile, sessions), plan and usage (budget, cloud storage used),
   own-key settings.
3. The API types are generated from the **web** edition's OpenAPI schema.
4. The web API process serves the build at `/` (DE-05).
5. Frontend tests for the auth flows and for budget/limit states (over
   budget, over storage, breaker tripped).

**Done when:** the whole V1 web flow (definition item 2) works against
local Postgres, with checks green in `apps/web`.

## Phase 7: Desktop sign-in and sync

Tasks:
1. **Desktop sign-in:** authorization code with PKCE through a loopback
   redirect, as native apps do (RFC 8252). The desktop opens the web sign-in
   page; the refresh token is stored in the OS keyring. Sign-out revokes it.
2. **Owner linking:** on first sign-in to a new account, the local owner
   UUID becomes the account id. For an existing account, local rows are
   re-owned in one transaction. Tested both ways.
3. **Sync protocol:**
   - push: change_log since the last acknowledged cursor;
   - pull: server changes since the server cursor;
   - batches are idempotent.
   The server checks ownership of every row id in every pushed change and
   rejects the whole batch on any failure (rule 14). Conflict rules are as in
   the plan (union for append-only rows, versions for artifacts, last-writer-
   wins by clock for scalar fields, tombstones for deletes). Write-once
   derived data syncs once per source version; raw files upload once per
   content hash. Rebuilt and device-local classes never leave the device.
4. **Per-course cloud toggle**, off by default, offered once at first
   sign-in (DE-04). Over the cloud storage cap, the course stays local-only
   and the UI says why. Nothing is blocked or deleted.
5. **"Stacks account" preset** in `configs/models.toml`, pointing at the
   proxy, with a `disclosure`. It can be chosen per task class, and
   budget-exhausted calls fall back to own-key or local.
6. **Tests:**
   - two SQLite desktops + one in-process server edit offline and converge;
   - a delete on one side reaches the other;
   - concurrent artifact edits keep both versions;
   - a crafted cross-account push is rejected;
   - a desktop that's never signed in behaves exactly as before.

**Done when:** all of the above pass on both dialects, and V1 definition
items 3 and 4 hold.

## Hand-off to manual testing

After phase 7, don't open a PR. Report to the user:
- what V1 does, and how to run each piece locally (desktop dev, the web
  server and worker, database setup);
- a **manual test checklist** that walks each V1 definition item, including
  offline sync and budget states;
- every place a placeholder or stand-in is in use;
- to back up `%LOCALAPPDATA%\io.github.rileyk05.stacks\` and `data/`
  before the first manual run, which applies migration 036 to real data;
- known gaps, and anything a stop rule deferred;
- what phase 6 (deploy) will need from the user.

## Progress

| Phase | Status | Commits |
|---|---|---|
| 0 Foundation | **done** 2026-11-29 (1577 tests, ruff, mypy, svelte-check, 65 frontend tests, build, cargo check, secret scan) | c06b166, 1af7841, + docs commit |
| 1 Ports | **done** 2026-11-29 (1599 tests, existing tests unmodified; API schema byte-identical; ruff, mypy, core-import check, secret scan) | see `git log --grep "Phase 1"` |
| 2 Tenancy + sync metadata | **done** 2026-11-29 (1607 tests incl. the route-generated cross-tenant suite, 99/100 rooted routes → 404; migration upgrade test; ruff, mypy, svelte-check, 65 frontend tests, core-import check, secret scan) | see `git log --grep "Phase 2"` |
| 3 Postgres adapter | **done** 2026-11-29 (2135 tests: full SQLite suite + Postgres half of ~30 dual-dialect modules incl. cross-tenant, retrieval, answer eval and RLS bypass tests; 9 override blocks for 335 queries; ruff, mypy, svelte-check, 65 frontend tests, core-import check, secret scan) | see `git log --grep "Phase 3"` |
| 4 Web identity, metering, proxy | **done** 2026-11-29 (web edition suite on Postgres: accounts, sessions, CSRF, throttle, tier routing, budgets, breaker, proxy, own keys, storage caps, log scrubbing; full suite, ruff, mypy, core-import check, secret scan) | 297fe48, 4a8408d, 38f7c76, 3e9be0d |
| 5a Shared packages | **done** 2026-11-29 (desktop CSS selectors identical, 1050; svelte-check, 61 desktop + 4 content tests, package import guard) | 297fe48, 4a8408d, 38f7c76, 3e9be0d |
| 5b Web app | **done** 2026-11-29 (svelte-check, 19 web tests, build with hashed CSP; SPA serving + hardening tests; V1 web flow walked in the browser on local Postgres, model answer left for manual testing) | 297fe48, 4a8408d, 38f7c76, 3e9be0d |
| 7 Desktop sign-in + sync | **done** 2026-11-29 (two SQLite desktops + Postgres hub converge after offline edits, deletes, concurrent artifact versions, files, storage cap, cross-account pushes rejected whole, PKCE sign-in, never-signed-in desktop unchanged; live desktop↔web round trip) | see `git log --grep "Phase 7"` |

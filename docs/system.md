# System design

Updated 2026-10-04. This document describes the current local-first desktop
system. Hosted accounts, Postgres, enrollment, tiers, and shared courses were
retired and remain only in git history.

## 1. Product shape

Stacks is one desktop application for one user and one local data directory.
It has three user-facing surfaces:

1. **Library window**: the primary course and memory interface for sources,
   saved chats, artifacts, models, data controls, and setup.
2. **Companion window**: an optional movable and resizable native window. The
   library creates it only after the user presses **Open companion**; it accepts
   context copied from any application and can stay above other apps.
3. **Office task pane**: an optional Word, Excel, and PowerPoint bridge. Office
   reads and writes its own documents through Office.js; Stacks supplies cited
   answers.

The companion and library are SvelteKit routes in Tauri webviews.
They share one Python backend child process and one SQLite database.

```mermaid
flowchart LR
    APP["Word / browser / PDF"] -->|copy context| COMP["Companion window"]
    LIB["Central library window"] -->|open on request| COMP
    COMP --> API["FastAPI /api"]
    LIB --> API
    OFFICE["Office task pane"] --> BRIDGE["HTTPS /office bridge"]
    BRIDGE --> TUTOR["Grounded assistant"]
    API --> TUTOR
    API --> DB[("SQLite + source files")]
    TUTOR --> RET["Retrieval + reranker"]
    RET --> DB
    TUTOR --> MODEL["Local or selected cloud model"]
```

## 2. Process topology

The Tauri shell starts first. It creates the visible `main` library window,
then launches `src.backend.serve`:

- Development uses the checkout virtualenv and `data/`.
- A packaged build uses the PyInstaller backend under Tauri resources and the
  per-user app-data directory.
- The backend binds a free loopback port and prints `STACKS_PORT=<port>`.
- The shell waits for `/api/health`, then gives the URL and a random per-launch
  token to its own webviews through `backend_info`.
- When the child exits, the shell invalidates readiness so restarting starts a
  new backend.
- API requests carry the token in `X-App-Token`.
- Closing backend stdin requests a clean shutdown. The shell kills the child if
  it does not stop within the shutdown deadline.
- The single-instance plugin brings the existing library forward instead of
  starting a second backend on the same database.

The companion is created on demand and closing it destroys only that webview.
Closing the library exits Stacks and shuts down the backend. There is no tray
process.

### Editions and ports

The backend is assembled from the active **edition**
(`src/backend/ports/edition.py`). An edition is one bundle of:
- **adapters:** `database`, `secrets`, `blobs`, `jobs`, `costs`;
- **what the API mounts:** routers plus the request dependencies that gate
  them;
- **who a request acts for:** `current_actor`, returning an `Actor` with an
  owner id, the edition and how the caller was authenticated;
- **lifecycle:** startup and shutdown steps.

`create_api()` mounts exactly the edition's routers, and the lifespan runs
its startup steps, then its services, then its shutdown steps. A router an
edition doesn't list is never imported or mounted, so no flag can enable a
desktop-only feature elsewhere.

The desktop edition (`editions/desktop`) is the default, and nothing opts
in to it:

| Port | Desktop adapter | Wraps |
|---|---|---|
| `database()` | `SQLiteDatabase` | `common/db.py`; classifies busy, unique-violation and missing-table errors |
| `secrets()` | `KeychainSecretStore` | `common/secrets.py` (OS credential store) |
| `blobs()` | `LocalBlobStore` | `common/storage.py` file functions, keyed by (course, source) |
| `active().jobs` | `InProcessJobs` | the ingestion worker's wake-up and the five in-process services |
| `costs()` | `LocalCostMeter` | `usage_repo`: the user's optional cloud budget before a call (skipped for local models), the usage ledger after |
| `current_actor` | `local_actor` | one local owner per database, created once in `app_settings` (`identity.local_owner_id`) |

Adapters look their seam up at call time, so a monkeypatched seam in a test
also takes effect through the port. The core packages (`ingest`, `rag`,
`retrieval`, `graph`, `artifacts`, `student_model`, `tutor`, `assistant`,
`memory`, `evals`) use only the ports. They never import `keyring`,
`sqlite3`, the keychain module or an edition, never call storage's file
functions, and never read a data-folder setting.
`scripts/check_core_imports.py` (run by `tests/test_core_imports.py`)
enforces this. The web edition (`editions/web`) supplies its own adapters
behind the same ports (`docs/plan-dual-edition.md`).

## 3. Data and storage

SQLite is the source of truth. Connections enable WAL, foreign keys, and FTS5.
Raw SQL lives in `src/backend/common/queries/`; append-only migrations live in
`src/backend/common/migrations/`.

### Tenancy and sync metadata (migration 036)

- **Identity.** `app_settings` holds `identity.local_owner_id` and
  `identity.device_id`, each created once. Backups and restores always
  keep both keys: every row refers to the owner.
- **Owners on every row.** Every table except `app_settings` and
  `schema_migrations` has an `owner_id`.
  - Existing rows were backfilled with the local owner.
  - A new row gets its owner from an `AFTER INSERT` trigger that calls
    `current_owner()`, so no insert can omit it.
- **`current_owner()`** is registered on every connection by `common/db.py`.
  It returns the owner of the actor bound to the current request or job
  (`ports/actor.py`). With nothing bound, it returns the database's local
  owner.
  - Every API request binds its actor through `bind_request_actor`, an
    *async* dependency, so the binding reaches sync endpoints run in the
    threadpool.
  - Background work runs unbound.
- **Ownership checks (security rule 5).**
  - Aggregate roots (a course, an assistant thread, a note) are read only
    through owner-checked lookups: `get_active`, `get_thread`,
    `active_course_exists` and the like. So `require_course` answers 404
    for another owner's course, and routes reach children only through
    their root.
  - Every query that spans roots filters `owner_id = current_owner()`:
    course lists, trash, discovery and search, upcoming deadlines, threads,
    notes, course memories, core-method observations, the usage ledger,
    and retrieval and graph candidates.
  - The assistant's tool reads check the owner on the row itself, because
    their ids come from the model.
  - System scans (`due_for_purge`, `all_course_ids`) stay unfiltered.
- **The proof** is `tests/test_cross_tenant.py`. Its route list comes from
  the app's OpenAPI schema, and owner B calls every mounted route with
  owner A's ids. 99 of the 100 routes rooted in A's data answer 404, and
  the one other rejects B's generated body before its handler runs. B's
  responses never contain A's data, and A's rows are unchanged afterwards.
- **Streaming routes** check their root before the stream starts: once
  streaming begins, the status is already 200.
- **Records never carry `owner_id`.** Wildcard queries return it, and
  `db.without_owner` drops it where a row becomes a strict record or a
  portable export. An imported course belongs to whoever imports it.
- **`passage_containers` stay immutable.** Their guard trigger allows
  exactly one update: the one-time owner stamp, with every other column
  unchanged.
- **Sync bookkeeping.** `change_log` (insert/update/delete per row key,
  with owner and device) and `tombstones` are filled by triggers on the
  synced classes only: authored, write-once derived and external mirror
  (`docs/plan-dual-edition.md`).
  - They record only while `app_settings` has `sync.linked`, so a desktop
    that never signs in writes nothing extra.
  - Backup copies and restores clear both tables, because they are this
    device's unsent state.
  - A re-inserted key clears its tombstone.

### Sync and desktop sign-in (phase 7)

The web database is the hub and each desktop a spoke with its full SQLite
copy (`src/backend/sync/`, a core package: it reaches the database only
through ports).

**Desktop sign-in** (`editions/desktop/account.py`,
`editions/web/accounts.py`) uses an authorization code with PKCE through a
loopback redirect (RFC 8252).
1. Settings → Stacks account opens `{server}/desktop-signin` with a
   challenge, a random state, and the desktop backend's own
   `/auth/callback`.
2. The signed-in browser approves (`POST /api/auth/desktop/authorize`,
   which takes the CSRF token, accepts loopback redirects only, and issues a
   5-minute, single-use, hashed code).
3. The callback, which is outside `/api` and carries no app token, accepts
   only a state this backend issued. It trades code plus verifier for a
   desktop session (`/api/auth/desktop/token`; a failed try burns the
   code).
4. The refresh token goes to the OS keyring. The access token is kept in
   memory only.

Sign-out revokes the session on the server, deletes the keyring entry and
unlinks. `STACKS_SERVER_URL` sets the server; the default is the local dev
server on :8001.

**Linking** (`sync/linking.py`) runs in one transaction:
- every local row is re-owned to the account id;
- `identity.local_owner_id` becomes the account id;
- the desktop gets a fresh device id, because a copied data folder would
  otherwise share one;
- `sync.linked` turns the change-log triggers on.

It's the same for a new account and for one with web data: rows are keyed
by UUIDs and merge on the next pull. Sync state lives in `app_settings`:
cursors, cloud courses (DE-04: none until switched on), and courses kept
local and why.

**The round** (`sync/client.py`) is push, then pull:
- **Push.** The change log since the last acknowledged sequence goes up,
  compacted to one change per row (first position, latest state), only for
  cloud courses. A course switched on is snapshotted into the log first.
- **Pull.** The hub's change log since the server cursor comes down, except
  this device's own changes. It's applied with `sync.linked` lifted inside
  the transaction (no echo) and foreign keys deferred.

Files move once each:
- `PUT /api/sync/blobs/{id}`, whose bytes must match the source's hash;
- `GET` for files added elsewhere.

`sources.uri`, `stored_encoding` and `chunks.chunk_rowid` are device-local
and never travel. Chunks are logged by `chunk_id` (migration 037).

**The hub** (`editions/web/sync_api.py`, `sync/engine.apply_push`):
- **Always logs.** The hub logs every synced change from any source (web
  edits too). The first time logging turns on, existing rows are logged
  once.
- **Records the origin.** A push records the sending device and the
  change's own clock (`stacks.device`, `stacks.clock`, migration 037).
- **Batches are idempotent** (`sync_batches`).
- **Rule 14 (ownership).** Before writing anything, the hub checks in the
  system scope that:
  - every pushed key that exists belongs to the actor;
  - every foreign key points at the actor's rows (or earlier in the batch);
  - every `course_id` is the actor's.
  One failure rejects the whole batch (403, worded the same whether a row
  exists elsewhere or not).
- **Writes** go through in the actor's scope with `owner_id` forced, and
  only columns from the live schema are written.
- **Storage caps.** Over a storage cap the hub answers 413. The desktop
  keeps that course local, records why, and sends the rest.

**Conflicts:**
- **UUID-keyed rows** merge as a union.
- **Artifact versions** are immutable. A second device's same-numbered
  version is renumbered by the hub and sent back to both, so both versions
  survive.
- **Everything else** is last-writer-wins per row by the change's clock,
  ties broken by device id.
- **A pull never overwrites** a newer local change that hasn't been
  pushed.
- **Deletes** travel and cascade.

The account-level assistant threads and core-method observations stay on
the device in V1.

**"Stacks account" preset** (`configs/models.toml`): Stacks credits through
`/api/proxy/v1`, keyed by the account's current access token
(`providers.ACCOUNT` hooks, set by the desktop edition). It resolves only
while signed in. The proxy's 429 over budget falls back to the local model
like any rate limit.

### Postgres (the web edition's database, phase 3)

`editions/web/postgres.py` puts Postgres behind the same `Database` port.
`db.connection()` dispatches on the active edition, so repository code runs
unchanged on both dialects.

- **Connections behave like Python's `sqlite3`.** Reads run in autocommit,
  and the first write opens a transaction: psycopg is in autocommit and
  `PgConnection` issues `BEGIN`. `in_transaction` is true only while a write
  is pending, so "never hold a write transaction across a model call" means
  the same on both dialects. An uncommitted transaction is rolled back on
  close.
- **Rows come back as on SQLite:** dicts with `UUID`, aware `datetime`,
  decoded JSON and `bytes`. Booleans are passed as the 0/1 that SQLite
  stores.
- **SQL translation** (`translate`):
  - `:name` and `?` placeholders become psycopg's, with literal `%` escaped,
    and strings, comments and `::` casts left alone;
  - an idiom pass rewrites the project's timestamp expression to `now()`,
    `IS [NOT] x` to `IS [NOT] DISTINCT FROM`, `INSERT OR IGNORE` to
    `ON CONFLICT DO NOTHING`, and `group_concat` to `string_agg`, and quotes
    the reserved alias `window`;
  - a placeholder used as a NULL test or a 0/1 condition gets a type.
- **Overrides** (`common/queries/postgres/<file>.sql`) replace only the
  blocks that still differ: full-text search, JSON manipulation, a few
  fingerprints. `queries.get` resolves them first on Postgres.
  `tests/test_postgres.py` fails if any query Postgres would run, override
  or translated shared text, still contains a SQLite-only construct.
  `backups.sql` is exempt, because it is desktop-only.
- **Schema.** `common/migrations/postgres/036_baseline.sql` is the SQLite
  schema at 036, applied by `migrate_postgres`. Every later SQLite migration
  needs a Postgres twin with the same number (tested). Differences:
  - `uuid`, `timestamptz`, `jsonb`, `bytea` and `bigint` types;
  - `owner_id NOT NULL DEFAULT current_owner()`;
  - `chunks.chunk_id` is the primary key;
  - `chunks.text_search`, a generated `tsvector` over the text with
    punctuation turned to spaces (so it tokenizes like FTS5), with a GIN
    index, replaces FTS5;
  - GLOB checks become regular expressions;
  - compatibility functions: `current_owner()`, `now_utc()`, `instr()`, a
    case-insensitive ICU collation `nocase`, and a `json_each(text|jsonb)`
    that yields `(key, value uuid)` for id lists;
  - one generic plpgsql trigger feeds `change_log` and `tombstones`, gated on
    `sync.linked` as on SQLite.
- **Row-level security** is enabled and **forced** on every table with an
  `owner_id`, `change_log` and `tombstones` included, through the policy
  `owner_id = current_owner()` (both `USING` and `WITH CHECK`).
  `current_owner()` reads `stacks.owner_id`, which `PgConnection` sets from
  the bound Actor before each statement. With nothing bound it is empty, so
  RLS shows nothing and accepts no write: the web edition fails closed.
  Tests prove the policy holds against raw SQL with no `WHERE` clause, and
  that the test role isn't a superuser.
- **Memoization.** The capability-memory memo keys on the database port's
  `change_token`. Postgres returns `None`, so it recomputes rather than risk
  stale rows.
- **Locks.** Nothing takes `FOR UPDATE`. The course write-lock
  (`UPDATE courses SET name = name`) takes Postgres's weaker `FOR NO KEY
  UPDATE` row lock, which is the lesson from the hosted deadlock (notes,
  2026-11-29).
- **Tests.** A module opts in to both dialects with `pytestmark =
  pytest.mark.usefixtures("dialect")`. The Postgres half needs
  `STACKS_TEST_PG_DSN`, from the environment or `.env`, for a non-superuser
  role that owns its database. A test that exercises SQLite itself carries
  `@pytest.mark.sqlite_only`. CI's `postgres` job runs `pytest -k postgres`
  against a Postgres 18 container.

The data directory contains:

- `course_assistant.db`: courses, source metadata, chunks, locators, retrieval
  traces, settings, chats, artifacts, versions, and usage records.
- `raw/`: original course files under generated names.
- model/runtime downloads managed by the runtime subsystem.
- Office add-in certificate and manifest state after the user connects Office.

Original sources are retained whole. Passage boundaries, search windows, embeddings, and similarity links can be rebuilt. Deleting a course moves
it to a 30-day trash; a bounded course-memory keepsake survives purge.

Course export creates a `.course` archive containing source files and portable
history. Imports validate the archive before making it live.

Optional library backups live under `backups/` and are off by default. Settings
controls automatic backups while Stacks is running, interval, retained count,
retention tier, and compression strength. Manual backups work while scheduling
is disabled. Turning scheduling off preserves existing copies; tier changes
affect future copies only. Purging live data does not erase older backups.

| Tier | Retained academic data | Omitted data |
| --- | --- | --- |
| Full | Saved database and referenced source files, including trash | Runtime/model downloads, credentials, certificates, unfinished WebView drafts |
| Partial | Sources, generated materials/versions, saved work documents, COURSE/CORE memory and supporting learning evidence | Chats/summaries, companion replies, usage/retrieval logs, answer cache, vectors |
| Heavy | Sources, generated materials/versions, saved work documents, citation passages | Partial omissions plus learning evidence/memory, practice results and teaching preferences |

Fast/balanced/maximum ZIP compression preserves retained content exactly.
Reduced snapshots are compacted so deleted text does not remain in free database
pages. No lossy rewriting, image downsampling, or document flattening is applied.
The online SQLite snapshot and its referenced raw files are hashed and checked;
missing/changing files fail the backup. Archives publish atomically, and rotation
only follows a successful new backup. Compression runs off the async event loop.

Recovery validates archive paths, sizes, hashes, supported schema, integrity, and
foreign keys before publishing a separate new folder. Machine configuration is
cleared; interrupted ingestion is reset. Reduced restores preserve saved citation
passages and queue active sources to rebuild omitted search data.
`scripts/restore_backup.py` provides offline folder recovery.

Desktop activation (`src/backend/activation.py`, B-14) completes recovery: the
shell stops the backend, runs the one-shot `stacks-backend --activate <id>`, and
restarts the backend against the activated library. Activation re-verifies the
archive, migrates the restored schema, and swaps the configured database and
the configured source-file folder (normally `<data dir>/raw`) while no writer
is open. A database path outside the data folder is that file, not a second
`course_assistant.db` inside the data folder. The previous library is moved
aside first, so a failure during the switch restores it and the app restarts
against the unchanged library. Downloaded models, the llama.cpp runtime, and
Office certificate state are machine setup and are left in place. The last
attempt's outcome is recorded in `.activation/last.json`. Recovering to a folder
prepares files; activating is the desktop restore. The full installed restart
journey remains the B-10 native gate.

### The web edition (phase 4)

`editions/web/app.py:create_web_app` serves `/api/auth` (sign-in, no actor
yet) and `/api` (the shared core routers, behind `csrf_guard` and the
signed-in actor). Desktop-only routers are never imported. Ingestion and
maintenance run in a separate worker process (`editions/web/worker.py`).

**Accounts (`accounts.py`, security rule 7).**
- **Passwords** use scrypt from the standard library, with the parameters in
  each hash. An unknown email still costs one hash, so timing doesn't reveal
  which emails exist.
- **Tokens** are random 256-bit values stored only as SHA-256 hashes:
  - access tokens last 15 minutes;
  - refresh tokens last 30 days and rotate within a family, and presenting a
    used one revokes the whole family;
  - one-time verification and reset tokens.
- **Revocation.** Changing or resetting the password deletes every token, on
  every device.
- **Throttling.** Failed sign-ins are throttled per normalized email and per
  client IP (`configs/auth.toml`).
- **No account probing.** Answers never reveal whether an email has an
  account.
- **Mail** goes to a console outbox in V1 (DE-06), never to the logs.

**Identity (`identity.py`).**
- **Browser:** HttpOnly/Secure/SameSite cookies, plus a readable CSRF cookie
  that every cookie-authenticated state change must echo in `X-CSRF-Token`.
- **Desktop:** bearer tokens, which skip CSRF because nothing ambient is
  sent.
- **The actor** always comes from a verified token.
- **Rate limits:** sign-in and the proxy are limited per account and per IP,
  in process (one dyno in V1).

**Metering (`metering.py`, rule 11, `configs/tiers.toml`).**
- **Routing.** The edition's `route_model` picks each task's model by the
  account's tier. If the account saved its own key for that provider, the
  call uses it, unmetered (`connection = own:<preset>`); otherwise it uses
  the platform key, metered (`platform:<preset>`). Routed calls never fall
  back to a local model.
- **Before a platform call:**
  - the email must be confirmed;
  - the tier's weekly token budget (interactive tasks) or ingestion budget
    (OCR) must have room;
  - the global breaker must be open (daily and weekly totals across every
    account, in `platform_spend`).
- **After every call:** an append-only `cost_ledger` row. Platform calls
  also add to the breaker's totals.
- **Refusals** are `PlatformBudgetError`, a `BudgetExceededError`, so the
  API answers 402 and the proxy 429.
- **Uploads** must fit the tier's per-course and total cloud storage caps
  (413 otherwise).
- **Output caps.** `generation.output_cap` bounds `max_tokens` on every
  request inside it, and the proxy applies each task's cap.

**The proxy (`proxy.py`).** `POST /api/proxy/v1/chat/completions` takes the
OpenAI shape a desktop already sends.
- The task comes from `X-Stacks-Task` or a `task` field and must be a known
  generation task.
- The request's `model` is ignored.
- The server runs the same `provider.generate` path, so routing, caps,
  metering and the breaker all apply.
- It answers in OpenAI shape; `stream: true` gets the answer as a single
  chunk in V1.

**Own keys (`keys.py`, rule 13).** Fernet under `STACKS_KEY_ENCRYPTION_KEY`,
per account and preset, under row-level security with no system-scope
exception. They're write-only: the client sees only the last four
characters.

**Logs (`logs.py`, rule 15).** A log-record factory scrubs every record:
bearer tokens, `token=`/`password=`/`key=` values, provider keys and
database URLs with passwords, and it cuts anything over 2000 characters.

**The system scope (`ports/actor.system_scope`).** Background loops that span
accounts enter it:
- the worker claims the next queued source;
- maintenance finds courses due for purge, and the orphan sweep reads every
  course and source.

The row-level security policies admit `stacks.system` next to
`current_owner()` (migration `web/001`).
- **Jobs run as their owner.** Each job then binds its owner: an ingestion
  run, a purge, a graph refresh. The ingestion heartbeat thread runs in a
  copy of the job's context.
- **The sweep guards itself.** It refuses to run on Postgres outside the
  system scope: without it, row-level security would hide every row, and
  every stored file would look orphaned.

**Configuration (rule 1).** Secrets come only from the environment:
- `STACKS_PG_DSN`, `STACKS_KEY_ENCRYPTION_KEY`;
- `STACKS_PLATFORM_<PRESET>_KEY`;
- `STACKS_COOKIE_SECURE`, `STACKS_PUBLIC_URL` (the https address email
  links point to), `STACKS_WEB_DIST` (optional build location).

In production the app and the worker refuse to start without the DSN, a
valid master key or an https public URL, or with insecure cookies.

## 4. Ingestion

The version-7 pipeline runs extraction, OCR when required, passage preparation,
and atomic index publication. Parsing and encoding run outside the write
transaction. Publication checks the live source/course and previous revision,
then replaces locators, parents, passages and window vectors together. A failed
replacement leaves the previous usable index and saved citations intact.
Each prepared publication has a unique revision, even on unchanged text, so an
older preparation cannot overwrite a newer result. Passage IDs remain stable.
Reindexing reuses validated search vectors from the prior revision when the
window text, pinned encoder and document prefix match. OCR batches separate
pages with a unique `<<<STACKS_PAGE>>>` line, so a `---` rule inside a
transcribed page cannot be mistaken for a boundary; checkpoints saved under
the older prompt still load through a legacy key.
PDF pages are read by pypdf and pypdfium2, and the better page wins. A page
with three or more rows whose cells line up takes pypdf's layout text, which
keeps table cells apart, unless that text breaks words the plain text has
whole: a chart's data rows beside prose look like a table, while layout mode
splits a kerned heading ("Unau th ori zed") and weaves the prose into the
chart's column.
The source picker exposes the prior usable index during a failed/pending refresh;
deleting the last explicitly selected source leaves an empty scope until the
student chooses again. Cache fingerprints follow active index revisions.
Historical ingestion stages remain readable as ledger strings.

`chunks` is the authoritative original-passage table, preserving historical
citation IDs. Containers represent a document and its authored chapters,
sections, slides or sheets. PDF font-based heading guesses are marked inferred.
Passages retain exact character spans, natural locators and original order.
No source text is discarded, including transitions and qualifications. Explicit
proofs/marked examples, introduced lists, Markdown tables, and display equations
with their definitions stay logical units across paragraph boundaries.
Unmarked or ambiguous structures still need evaluation on real materials.

`configs/passages.toml` owns structural/semantic boundaries and token limits.
The installed encoder can propose breaks between ordinary paragraphs; failure
falls back to structure with a recorded warning. A boundary is encoded only
when the merge loop could use its score: neighbors too large to join under
`target_tokens`, or cut by structure, are split without it, and a block that
joins neither neighbor is encoded once, as its own search window. Long
documents first screen candidates with a small mean-pooled MiniLM; a
high-confidence continuation skips the full comparison, while every other
boundary still uses the installed encoder, so the screen cannot create a
split. Ordinary
files encode the same text as before; a long document no longer encodes most
of it twice once the 512-vector window cache is full (an invented
600-paragraph textbook: 390k tokens to 195k, identical passages). Long logical units retain one
identity while overlapping bounded windows provide searchable vectors. Window
encoding uses the encoder's untruncated tokenizer, never a character-to-token
estimate. ONNX embeddings and reranking run in process; Torch remains a
development-only parity tool. The search and rerank encoders hold 0.7 GB or
more once loaded (ONNX Runtime keeps its peak buffers in an arena until the
session is dropped), so `provider.release_encoders_forever` frees them after
`release_after_idle_seconds` (configs/embeddings.toml, 300) without a call. An
in-use count guards the release, so an indexing pass is never unloaded under
it; the next search or upload loads them again. The bundled llama-server runs
with `--sleep-idle-seconds` and a bounded `--cache-ram` (configs/runtime.toml):
asleep, it frees the weights and KV cache but keeps its process, port and
`/health`, so the supervisor sees no crash and the next request wakes it.
`serve.py` limits OpenBLAS to one thread before numpy loads; numpy only scores
vectors here, and each OpenBLAS thread reserves about 32 MB. Windows runs a
windowless background process such as the backend in EcoQoS, on its
efficiency cores, which on battery cut the embedder to a tenth of its speed.
`common/power.py` counts work someone waits on (an encoder call, a source
being indexed) and opts the process out of execution-speed throttling only
while that count is above zero, unless Battery Saver is on. Each encoder
session uses half the logical cores (`[cpu] encoder_threads`), and
llama-server splits `--threads` (half, for memory-bound generation) from
`--threads-batch` (all but one, for the prompt): one thread per core made
every step wait for the slowest core.

The encoders run on a GPU when one works (`common/accelerators.py`,
`[device]` in configs/embeddings.toml). Candidates come from the installed
ONNX Runtime build: CUDA, MIGraphX or ROCm when the build includes them
(developer installs of `onnxruntime-gpu` or AMD's builds; the app does not
ship vendor runtimes), then DirectML from the Windows ML build, which the
Windows app ships and which runs on Intel Arc, AMD and NVIDIA GPUs alike.
DirectML is offered only when Windows lists a hardware GPU for it, so a
machine with software rendering only stays on the CPU. `encoders._place`
treats a GPU as usable only when ONNX Runtime really placed the session on it
(it silently retries on the CPU when a provider fails) and, the first time,
when fixed probe inputs give the CPU's output (cosine 0.9999 for vectors,
logits within 0.05 in the same order). The verdict is stored per provider,
device, ONNX Runtime version and model in `models/encoders/devices.json`; a
failure is retried after a week or an update, and a problem writing our own
files is not counted against the GPU. A GPU run that fails later (driver
reset, out of memory) switches that encoder to the CPU and retries the batch,
and the rest of the process stays on the CPU. DirectML does not implement
ONNX's `Gelu`, which ran all 22 of the embedder's activations on the CPU with
a copy each way; `common/onnx_graph.py` rewrites exact Gelu as
`0.5·x·(1+erf(x/√2))` by editing the protobuf directly (no `onnx` package) into
a small `model.gpu-<hash>.onnx` beside the original that reads the same
weights file.

After indexing, a type change or a removal, the course's syllabus text is read
again for two kinds of derived data (`common/syllabus_sync.py`): the weeks each
reading belongs to, and the course's assessments (`common/assessments.py`,
migration 026). An assessment comes from a grade breakdown of two or more
"title weight%" lines, matched by normalized title to dated outline lines
("September 30: FIRST EXAMINATION"), or from a dated line that names graded
work. A letter-grade scale, prose that mentions a percentage, and "No Class" or
review-session lines are not assessments. Undated months take their year from
the term ("Fall 2026" in the text, a filename code such as `F26`, or the upload
date). Each derived row keeps the lines and pages it was read from. Its
`syllabus_key` (the normalized title) is its identity across refreshes: editing
its title, kind, date, time or weight makes it hand-set, which the refresh then
leaves alone, and dismissing it leaves a tombstone. A grade or done state is
progress, not a definition, so the row still follows the syllabus. A refresh
never deletes a row that carries progress. The Assessments tab edits these rows
and shows the grade so far (only graded, weighted work counts toward it);
`GET /assessments/upcoming` lists open, dated work across live courses. Course
exports carry hand-set rows and rows with progress, while untouched syllabus
rows are derived again on import.

A course can follow a Canvas course (`src/backend/canvas/`, migration 027).
The student connects once in Settings with their school's Canvas address,
in one of two ways. Where the school allows personal access tokens, they
paste one. Where it does not, **Sign in to Canvas** opens the school's
Canvas in a window of the desktop shell (`src-tauri/src/canvas.rs`); the
student signs in there with the school's own SSO, and the shell reads that
window's cookies for the Canvas site (`cookies_for_url`, from an async
command: a synchronous one deadlocks WebView2) and hands them to
`PUT /canvas/session`. The window's label is in no capability file, so the
remote page can call no command, and it keeps its own WebView2 profile.
Either credential is checked against `GET /users/self` and kept in the OS
credential store, never in SQLite; connecting one way forgets the other.
The client signs requests with `Authorization: Bearer` or `Cookie`
accordingly, strips the `while(1);` guard Canvas puts before JSON it answers
to a session, and reads a 401 with status `unauthenticated` (or a redirect to
`/login`) as an ended sign-in. A session is read-only twice over: Canvas
refuses any change made with a session unless it carries the page's CSRF
token, which Stacks never sends. The client is read-only by
construction: it has no method but GET, because a Canvas token can do
anything its user can, so the guarantee has to live in Stacks. The token is
sent only to the Canvas host; pagination links and file redirects to another
host (Canvas serves files from a CDN) are followed without it. Importing a
Canvas course creates a course and links it (`canvas_courses`); a sync then
runs on a worker thread, one sync at a time, and stores:

- files (the course's Files, or the files its modules link when the Files
  page is hidden from students) through the normal upload path, so they are
  deduplicated by content, sniffed for type and queued for indexing. A file
  already picked by hand is adopted, not duplicated;
- module pages and the syllabus page, converted from HTML to Markdown (the
  syllabus as a syllabus source, so the outline and assessment readers see
  it);
- the week of each module that names one ("Week 3: Parties") as week origin
  `canvas`, ranked user > canvas > filename > syllabus: the module is this
  term's placement, while a filename may be reused from an earlier term;
- assignments as assessments of origin `canvas`, weighted as the gradebook
  computes the course grade (a group's weight split by points, or each
  assignment's share of all points; drop rules are not modeled).

Each file and page is remembered with Canvas's version (`canvas_items`), so
the next sync downloads only what changed. A changed file replaces its old
source, carrying the student's type and hand-set weeks over. A source the
student deletes leaves its `canvas_items` row with no source (ON DELETE SET
NULL), and the sync does not bring it back. Canvas outranks the syllabus for
assessments: a Canvas assignment takes over the syllabus row that names it
(keeping its id, progress and evidence), and a syllabus line that a Canvas
assignment or assignment group covers ("Lecture Attendance" and the group
"Attendance") is no longer derived. A hand edit makes a Canvas row the
student's, and `canvas_definition` lets "Use Canvas" restore it offline.
`grade_origin` records who entered each grade: a Canvas regrade arrives, and
a typed grade is never overwritten. An assignment Canvas drops is removed, or
kept as the student's when it carries progress or edits. Unlinking keeps
everything synced. A course export carries Canvas rows as the student's own.

## 5. Retrieval and grounding

Keyword, vector and one-hop similarity retrieval resolve to the same eligible
original passage IDs. Course/source filters apply before candidate limits;
an explicit empty source selection stays empty. Multiple window hits deduplicate
to their owning passage, and candidates whose normalized text is identical
collapse to one (their layers merge). Nearby context stays within the same
source parent, uses encoder continuity when available, and preserves explicit
qualifications.
Vector search scans bounded batches and retains each passage's best window.
Opening a course or a saved chat with searchable passages can preload the
verified local embedding encoder after sending the response. A missing model
is downloaded only when an operation actually needs it. A cached answer skips
both query embedding and generation. Reranking groups inputs by token length
within the candidate pool to cut padding, then restores scores to candidate
order. Passage and locator metadata are loaded for the material the tutor reads.

Explicit references in a question are routed before searching: a named label
("Table 2.2") is pinned as an FTS5 phrase ahead of the fused result, and a
named week ("Week 3", "Weeks 1-5", "Weeks 1, 2 and 3") narrows the search to
the sources placed in that week, failing open when none match. A source's weeks
come from `source_weeks` (`common/source_weeks.py`), in precedence order: weeks
set by hand in the Sources panel, a week in the filename ("Week3_Sep9.pdf"),
then weeks matched from the syllabus outline (`common/syllabus_outline.py`). The
outline match reads each "Week N" heading's reading entries and places a file
whose name carries the entry's first-author surname and year, using page or
chapter ranges to choose between an author's entries; a file it cannot place
precisely (a textbook read most weeks) gets no week. A source can have several
weeks. Syllabus weeks are recomputed after indexing, a type change, or a
removal; only hand-set weeks travel in a `.course` export. A named kind of
source narrows within that week: "readings" or "articles" (or "the Ortiz
reading") keeps textbook and notes sources, "slides" or "lecture" keeps slides,
and "not the lecture" excludes them. Naming both kinds narrows nothing, and a
kind with no source of that type fails open. A kind alone does not make a
follow-up self-contained. A name mentioned as an author ("the Fraga reading",
"Fraga's argument", "according to Fraga", "what does Fraga mean") narrows
within the kind to readings whose filename starts with that whole name
("Mora" is not "Morales"); slides and the syllabus name no author. A name that
matches no filename, or a question that also reaches past it ("the other
readings", "the lecture"), narrows nothing. A resolved author, like a named
week or label, also skips the tutor's relevance gate. A label
pin is not narrowed by a week named in the same question. A duration ("2 weeks
3 hours") is not a week address. A follow-up that names such an address is
searched on its own, not with the earlier questions. A quiz or study guide
whose subject is only that week span is answered from a spread of the matching
sources, not from a keyword search for "exam". These filters are tunable under
`[route]` in `configs/retrieval.toml`.

Reranking chooses anchors; their related context travels with them rather than
competing independently against the question. Fusion keeps `final_k` candidates
(wide enough that a strong embedding hit is not cut before it is scored), and
admits up to `embedding_only_quota` passages that only the embedding seam found:
a title page that says each search word once ranks low by keyword but can be
the best passage in the course. Two
modes share one merge step (`[rerank] mode`): `top_k` (the default) keeps the
fused order trimmed to `generation_k`; `score` scores the whole wide pool and
keeps what clears a relevance floor (`min_score`, `max_drop`), also capped at
`generation_k`, falling back to `top_k` if the reranker is unavailable. Pinned
label passages survive both. `score` ships off until its floor is calibrated
with `scripts/calibrate_rerank.py`. An answer that does not see the fact says
it could not find it in the passages retrieved for the question.

The tutor's answer path also applies a relevance gate (`relevance_floor`, in
either mode): when the best candidate scores below it, the turn is recorded as
"nothing relevant" instead of answered from unrelated passages. It is a gate,
not a filter: once one passage clears it, selection is unchanged, because the
encoder can score the right passage low on a task request. Candidates are
scored against the search text (the follow-up joined with the earlier
question), not the raw follow-up. A question that names a week or a label, or
that pins a label passage, skips the gate, and an unavailable reranker never
refuses. Edits, essay critique and the Office assistant do not ask for it.

The generation material budget and per-passage limit are separate from logical
passage size. A long unit is read from its best matching window and labeled
partial. Traces/citations retain exact character coverage, related anchors,
retrieval layers, and saved-material provenance. The source viewer exposes
ordered continuation and the stored parent/similarity outline. These material
budgets use the embedding tokenizer; they do not guarantee that an arbitrarily
configured generation model can fit its entire prompt and conversation history.

Course settings offer **Also search saved study materials**, off by default.
Only saved artifacts with model/legacy-annotation provenance are eligible;
search reads their latest saved version. They are lower-weight keyword lookup
aids that return original supporting passages, never a replacement factual
index. Every support passage must still be eligible under the selected sources.
Missing/excluded support suppresses the whole aid. Toggle/version changes take
effect on the next request; generated lookup disables answer-cache reuse.
A reply withheld because it cited a passage it was not given is not cached.
Student-memory panels and work-document captures are not indexed as course facts.

Two eval harnesses record whether behavior regressed. The retrieval eval
(`retrieval/evals.py`) scores each seam (`keyword`, `embedding`, `graph`) and
the fusion for recall@k, precision@k, and reciprocal rank against committed
label cases, plus `fusion_beats_best_single`; a case may also assert a
`min_source_share` over `expected_source` filename substrings, or mark
`expect_empty` (reported as `empty_correct`) for material the course cannot
answer. A case with no expected labels is rejected at load unless it is one of
those two kinds. `scripts/eval_retrieval.py` runs the same cases read-only
against a real course database. The answer eval (`evals/answer.py`) is the generation-side
twin: mechanical kinds (green/cold/yellow/red/workspace) check citations,
refusal, steering and structure with regex/parse/DB-join only. Its expectation
keys are now enforced, not decorative. Independently reviewed correctness cases
live in `data/eval/answer/semantic_cases.json` and are scored by a model judge
(`evals/judge.py`) through a separate `run_semantic_eval`, so a deterministic
gate never depends on a judge and a judge's verdict is recorded as an opinion,
not ground truth. `scripts/eval_models.py --semantic` runs both.

Substantive answers cite numbered original material. Empty retrieval is refused,
and unsupported structured output is withheld. Valid citation IDs and green
tests do not establish that a generated explanation, quiz key, or program is
correct; independently reviewed acceptance remains B-06/B-07.

## 6. Tutor, conversations, and companion

The tutor frames a request, retrieves allowed course material, builds a fenced
prompt, calls the selected provider, validates citations, and returns text plus
citation metadata.
Plain answers place numbered evidence before chat history and the question.
The local runner can reuse their shared prompt prefix on follow-ups that
retrieve the same evidence in the same order. Passage IDs stay in the trace,
where the numbered citations map back to their original locations.
An uncited substantive answer gets one bounded citation retry. A reply that
still lacks citations is withheld and skipped by the answer cache. Explicit
missing-evidence replies and graded-work steering can be uncited.

Desktop chat streams progress and completed paragraphs with in-range citations
when the provider streams text. The final answer and source links appear after
validation and the saved turn commits. Stop closes the upstream HTTP request.
An interrupted turn rolls back before it commits, and a provider request that
ended without reported usage is marked accordingly in the usage ledger.

Saved conversations retain raw turns and a rolling summary for limited model
contexts. After the first summary, three older exchanges are folded per call.
Pending exchanges remain in the prompt within a bounded recent window, and
only one summary can run per conversation at a time. Source-scope changes
still trigger topic-only summaries. Workspace blocks can produce validated quizzes, documents, HTML,
code, sheets, and slide decks; the frontend renders them but never executes
model-authored code.
Quiz generation checks the requested count after validation and practice
selection. A repair carries forward valid questions and asks for the missing
count. The tutor accepts the observed MiniMax quiz and sheet field shapes,
then validates the normalized content with the same citation and answer gates.

When the student changes a chat's source selection (or a selected source is
deleted), the conversation records a scope revision at the last message
(migration 018). From then on the earlier turns are context for the topic only:
the answer prompt carries a trusted instruction that they are not course facts
and that the answer must read only the numbered material now selected, and the
rolling summary is updated with a topic-only prompt that keeps the student's
questions and confusion but drops the explained facts. The follow-up is answered
from the current selection, so a question the excluded source alone supported
comes back as an honest "nothing in the course materials" limitation. New
retrieval was already scoped before candidate limits; this closes the context
path (B-02).

Task routing separates explanation from artifact requests. Empty or truncated
model output is rejected; malformed non-quiz artifacts get one bounded repair
attempt, quizzes up to two. Placeholder output is withheld. Python artifacts
are compiled for syntax without execution. These gates do not prove factual
or functional correctness; independently reviewed acceptance remains B-06.

Document/deck generation uses transient section/slide arrays with paragraph arrays
instead of asking a constrained string to preserve all Markdown boundaries.
The app assembles them into the existing document `content` or slide `deck` before
workspace citation validation; storage, adoption, editing, archives and exports
retain their existing contracts. Empty/title-only units, duplicate slides and
incorrect explicitly requested slide counts are withheld. Legacy Markdown output
still passes through the same gate. This structure does not add multi-call cutoff
recovery or establish academic correctness.

`POST /api/companion/assist` reuses the Office assistant request and response
contract. The companion therefore shares the same source-grounding and graded
work rules as the Office pane. Saved document assistance uses work sessions described in section 13.
The legacy selection-assistance endpoint remains separate.

### Collaborative Course Browser

The course workspace includes a `Browser` tab (`BrowserPanel.svelte`) paired on desktop
with a dedicated Tauri v2 secondary window (`stacks-browser` in `src-tauri/src/browser.rs`).
The window keeps a separate persistent web profile directory (`stacks-browser` under app
local data) so university SSO logins persist across sessions while remaining excluded from
Tauri capability grants (remote sites have zero Tauri IPC access). An injected initialization
script (`HARNESS_JS`) adds a Shadow DOM collaboration pill and extracts page text, selection,
and numbered interactive elements `[1]..[N]` while respecting human input (signaling takeover
when the user clicks, types, or scrolls during an agent step).

The backend exposes four collaborative browser routes under `/api/courses/{course_id}/browser/`:

- `POST /inspect`: Validates HTTP/HTTPS public URLs (blocking private, loopback, link-local,
  and metadata addresses), merges live DOM snapshots or fetches remote HTML/PDF pages, and
  returns Markdown content, numbered elements, login detection (`needs_login`), and graded-page
  signals (`is_graded_page`).
- `POST /clip`: Imports the current webpage (as Markdown) or remote PDF into course sources via
  `sources_repo.upload_source` and triggers background ingestion.
- `POST /connect-work`: Creates or updates a `WorkSession` with `origin="browser"` and
  `external_id` set to the active URL so `WorkCompanion` tutors alongside the open webpage.
- `POST /step`: Plans one bounded computer-use action (`navigate`, `click`, `type`, `scroll`,
  `highlight`, `clip_source`, `hand_off`, `done`) using `[prompt.browser_agent]` wrapped in
  `grounded_prompt`. The planner sees bounded, goal-ranked page excerpts, compact numbered
  controls, and recent actions for the current goal. Direct requests to save the current page
  and direct scroll requests in preview-only mode skip model generation. A terminal clip
  completes once the source is saved. Human takeover requests, login pages, graded goals
  (`is_graded_request`), and graded submission controls (`is_submit_or_graded`) trigger immediate
  hand-off or refusal.

## 7. Artifacts

Course artifacts are typed JSON objects: notes, schedules, study decks,
quizzes, flashcards, code, charts, and mind maps. Every save creates a version and checks
that cited chunk IDs belong to the course. Model edits arrive as proposals;
accepting one becomes a normal versioned save.

Exports create Markdown, CSV, text, Word, Excel, PowerPoint, or chart HTML as
appropriate. Exported content carries a Sources section. Model-authored chart
HTML is placed in a sandboxed iframe with a restrictive content security policy
before it leaves the app.

Saving a generated workspace sends the visible edited draft, preserving its
original kind, title, source identity, and chat provenance. Student edits become
student-authored artifact content; the original chat response remains intact.
The first save adopts one persistent artifact per course/message/item. Identical
retries return that artifact; a differing retry directs the user to its editor
or explicit Save a copy. Migration 010 enforces this identity; old artifacts
without the new identity are not guessed into it. Course export/import remaps
message IDs to preserve adopted identity. Later edits create versions of the
same material. Explicit copies retain provenance and cite the captured version.

Autosaves serialize. Flush waits for active saves and then any newer edits;
failures stop automatic retry, preserve the draft, and block dependent actions
or in-app navigation. Export/propose/restore/copy require successful flush.
Model proposals are tied to the source version and local revision. Failed
acceptance retains source metadata and model-save intent for explicit retry.
Optimistic version conflicts retain the local draft for inspection/copy rather
than overwriting newer server content.

IndexedDB preserves unfinished generated documents/tables/slides before first
save and dirty persistent material edits. Records are isolated by writer;
cleanup matches revision/writer, and a delayed read cannot replace newer typing.
Recovery uses the saved base version and exposes conflicting drafts. Permanent
course purge clears its local drafts; startup reconciliation clears records for
missing courses/material/messages only after successful server reads.
This recovery storage belongs to the browser/WebView, not the backend archive:
clearing browser data can erase drafts, and library backups include saved work
only. Persistence failures are visible. Disposal cancels timers/listeners.
Browser unload can warn before a draft is durable but cannot await HTTP saves;
native window-close/crash behavior remains an installed-platform gate.

Workspace/saved sheet body cells and quiz editor options use wrapping textareas
that grow after input/value changes and width changes, including read-only cells.
Saved sheet Enter moves to the next row, Shift+Enter inserts a newline and
Alt+Arrow moves between rows; plain arrows and IME commits remain text editing.

### Interactive mind maps

`MindMapContent` is shared by workspace generation, saved artifacts, model-edit
proposals, Markdown export, and portable archives. Nonempty maps require unique
named nodes, cited connections, a branch forest with at most one parent per node,
and no missing endpoints, cycles, self-links, duplicate pairs, or isolated nodes.
Saved content is bounded to 24 nodes/36 edges; generation asks for at most 12/18.
Migration 012 extends the old artifact kind constraint while preserving versions,
foreign-key cascades, and adopted identity; generated quiz request IDs are unique.

`MindMapView.svelte` uses positioned HTML buttons and SVG paths without embedded
model-authored HTML. Colors identify root branches. Topic selection, progressive
expansion, focus/show-all, comparison toggle, scrolling, zoom, and Fit share one
deterministic layout. Visible connection buttons and named-connection lists open
details/evidence. Similarity adjacency influences root ordering; distance is a
layout heuristic, not an embedding score. Focus and practice membership traverse
branch edges only. Source slots retain their original numbering when unavailable.
Opening a chat workspace automatically loads its cited passages.

Generated node descriptions and edge evidence are literal excerpts selected by
the application from cited material naming the topic or both endpoints. Edge
captions are neutral. Original model citation numbers are checked before excerpts
are attached, and unusable maps receive bounded repair before being withheld.
Co-occurrence and exact quotes cannot establish the inferred relationship or
branch direction. Proposed model edits must also retain literal supporting
excerpts; the student reviews them before saving. This is a conservative passage
map, not an exhaustive knowledge graph or verified semantic classification.

`POST /courses/{course_id}/mind-map/study` resolves a saved assistant message/item
or exact artifact version. Explain uses the selected node's passages; Quiz uses
its branch and descendants, with exact topic labels and existing fresh-question
allocation. Similarity neighbors cannot expand that scope. Missing or currently
excluded sources block generation. Live originating chat model choices apply to
both actions and to later quiz help. Inference holds no SQLite writer transaction;
the origin/source context is checked again before delivery or saving.

Explain remains transient. Quiz creates a normal versioned course artifact and
uses the existing complete-suite assessment, Hint/Explain, ratings, and restored
attempts. A failed response retries its request UUID without creating duplicates;
replay returns the current saved quiz version. Changed map/topic selection clears
visible help and rejects late replies. Unsaved conflicting maps block study.
Map generation/exploration/Explain write no capability, experiment, teaching,
or CORE evidence. Only deliberate quiz submissions use the normal learning path.
Archives remap map/quiz/message provenance and request IDs; Markdown export carries
topics, relationship kinds, and Sources. Interactive HTML export is not provided.

Real local checks found undercoverage, unsourced explanatory paraphrases, and
potentially ambiguous quiz alternatives after source anchoring. Structural and
literal-evidence checks do not establish generated pedagogical quality (B-06).

## 8. Models and privacy

All generation goes through `src/backend/common/provider.py`. Task classes map
to a provider choice stored in local settings:

- bundled llama.cpp runtime and a downloaded GGUF model;
- OpenRouter;
- OpenAI;
- another OpenAI-compatible endpoint.

API keys live in the OS keychain. A cloud provider is used only after the user
selects it and sees the disclosure. Usage is written to a local ledger and can
be limited by a monthly token budget.

`common/generation.py` owns bounded output recovery behind that seam. A nested
operation shares logical-call, HTTP-request, elapsed-time and estimated requested
token allowances from `configs/generation.toml`; schema fallbacks/content repairs
cannot reset them. Composition, artifact proposals and each OCR batch open an
operation; ordinary tutor/quiz-help/Office/companion calls open one at the provider.
Provider choice is pinned per task class/explicit choice until the operation ends.
A successful rate-limit fallback remains visible on later repair results.
The MiniMax M3.1 Flash profile returns the rate-limit error without changing models.

Model profiles specify preferred output and optional output/context limits.
The bundled runtime's actual 8,192-token context allocation takes precedence over
a larger profile. Prompt/schema/framing costs use an explicit UTF-8 byte estimate
plus a context margin, not encoder tokens or an exact generation tokenizer.
Unknown context/output capacities stay unknown; the unprofiled fallback is 2,048
tokens. MiMo's exact round-2 model ID now has the empirically used 16,384-token
preference without an invented capacity claim. Reasoning profiles retain their
preferred allowance even for short answers.

Cutoff or reasoning-only responses may regenerate the same complete unit with a
wider allowance when the configured ceiling and estimated context permit it.
Incomplete JSON is never concatenated or published. Empty responses have a
separate one-retry bound; background summary/research/judge calls do not recover.
Image token costs are unknown, so image calls cannot widen within a known context
window. Cancellation and provider errors propagate; late replies fail without
publishing. HTTP timeouts are clamped to remaining time, and cloud budget is
checked before each HTTP attempt. Provider-reported usage is recorded before
validation; missing usage is flagged on `GenerationResult`/operation diagnostics
and in the persisted ledger. Migration 022 keeps historical reporting status
unknown; new rows distinguish complete reporting from incomplete/malformed usage.
Supplied partial counts remain in totals, while unavailable values contribute zero
without claiming a measured zero. Settings labels totals as reported usage and
shows incomplete/unverified request counts by model and for the cloud month.
Local requests are excluded from cloud counts. Full backups preserve reporting
status; reduced tiers omit usage as before. Optional malformed usage cannot
discard a usable answer; unreadable completion shapes remain actionable failures.
HTTP 200 failure envelopes retain supplied usage before failure; unreadable 200
replies record unknown usage rather than disappearing from the ledger.
These internal operation reservations are not a financial cap. Independent
material units/checkpoints, prose continuation and input compaction remain planned.

Uploaded material is untrusted data. It is fenced by
`prompt_registry.grounded_prompt` and cannot supply system instructions.

## 9. Office bridge

On Windows and macOS, connecting Office performs per-user setup:

1. Create a localhost certificate from a throwaway local CA.
2. Ask the platform to trust the CA (Windows roots or Mac login keychain).
3. Render and register the add-in manifest for the fixed Office HTTPS port.
4. Start the pane host alongside the desktop backend.

The pane calls `/office/courses`, `/office/assist`, and `/office/read` on the
same HTTPS origin. An answer that cites a passage it was not given is refused
with 422, as graded work is. Host adapters use Word, Excel, or PowerPoint APIs with the
Office Common API as fallback. Document mutations always go through Office.js;
the backend never rewrites a `.docx`, `.xlsx`, or `.pptx`.

Direct document readers and the process-local live broker connect Office to saved
companion work sessions. Typing a message requests a bounded document refresh;
the pane polls commands and publishes text only on request. Connections are
ephemeral, identity-scoped, and outside learning memory. Mac setup has mocked
coverage but awaits native smoke tests. Section 14 defines the live-reader contract.

## 10. Frontend and desktop security

### Shared frontend packages (phase 5a)

The desktop app (`apps/desktop`) and the web app (`apps/web`, phase 5b) are
separate apps over three npm-workspace packages. Each app imports them by
name (`@stacks/ui/Icon.svelte`, `@stacks/content/render`):

- **`@stacks/ui`:** presentational components (Icon, Button, Badge, Card,
  Popover, Select, TextInput, Spinner, Skeleton, EmptyState, PageHeader,
  Monogram, ResizableSplit), `format`/`labels` helpers, the textarea action,
  and `tokens.css`, the design tokens plus the shared component styles. An
  app's stylesheet imports it after `@import 'tailwindcss'` and adds
  `@source` lines for the packages, so Tailwind generates their classes.
- **`@stacks/content`:** the one place model output becomes HTML. The
  `sanitize` (DOMPurify) and `render` (markdown, KaTeX, citation links)
  modules, `RichText`, citation chips, and the TipTap `DocEditor` live here.
  Both apps sanitize identically, and a fix lands in both (security rule 10).
- **`@stacks/api-client`:** `ApiError` and `createApiClient<Paths>`
  (openapi-fetch). An app passes its base URL, readiness, credentials
  (`authorize`: the desktop's app token, the web's CSRF header) and request
  log.

Packages never import Tauri, SvelteKit's `$app`, an app's `$lib`, or
anything under `apps/`. Every `@stacks/...` import must name an export its
package declares. `tests/test_frontend_packages.py` enforces both. The
extraction changed no styling: the desktop build's CSS has the same 1050
class selectors before and after.


- The static SvelteKit build is embedded in Tauri.
- The library and companion have separate Tauri capability files. Only the
  library receives file dialogs and external URL/file reveal permissions.
- External links open through the OS browser and are scoped to Tauri's default
  HTTP, HTTPS, mail, and telephone URL set.
- Model Markdown and workspace HTML are sanitized with DOMPurify before render.
- The desktop API binds to loopback and expects the per-launch token in packaged
  operation.
- The Tauri content security policy allows only embedded assets, IPC, and the
  loopback backend.

### Discovery and navigation

The SPA opens on a library overview (`GET /overview`). One read-only call
returns counts, per-course source/artifact/chat totals and last activity, the
next open assessment date per course, upcoming assessments across live courses,
and the most recent course chats, artifacts, and assistant threads. It never
mutates state and never calls a model.

`GET /search?q=<text>&limit=<n>` is the cross-course discovery seam. It does
case-insensitive substring matching against course names, source filenames and
types, exact passages inside indexed files (one hit per file at the earliest
matching chunk), conversation titles and message text, artifact titles and
typed content, assessment titles, assistant thread titles/messages, and
assistant notes. Each hit carries its kind, target id, optional course and
source context, and timestamp; the frontend maps that to the exact page and
highlights the matched words. A passage hit opens the source viewer at its
chunk. Search is local SQL only. It complements retrieval: retrieval answers
from passages, while discovery finds the file, passage, chat, material, or
deadline to open.

The shell mounts one command palette app-wide. **Ctrl K** (Cmd K) opens it,
**Ctrl J** toggles the assistant panel, and Escape closes the palette. An empty
palette shows commands, recently opened courses (localStorage only), and the
course list; typing shows grouped hits plus an **Ask Stacks** action for the
same text. `/search?q=…` is the full grouped results page. Course-local lists
also filter in place: chats by title and day group, sources by name/type and
index status, artifacts by title/kind, and assessments by title and open/done.

### The web app (phase 5b)

`apps/web` is a static SvelteKit SPA. `create_web_app` serves its build at
`/` (`editions/web/spa.py`, DE-05) after mounting `/api/auth` and `/api`:
a path naming a file in the build gets that file (hashed bundles cached for
a year), any other path gets `index.html`, and an unknown `/api/...` path
stays a JSON 404. Paths can't leave the build directory. `STACKS_WEB_DIST`
overrides the build location; with no build the API runs alone.

**Browser hardening.**
- Every response gets `frame-ancestors 'none'`, `nosniff`, `X-Frame-Options:
  DENY`, `Referrer-Policy: same-origin`, `Cross-Origin-Opener-Policy` and a
  closed `Permissions-Policy` (`spa.Hardening`).
- The page's script policy is a CSP `<meta>` that SvelteKit writes with
  hashes of its own inline scripts (`kit.csp`). There is no inline script of
  ours (the theme pre-paint is `static/theme.js`). Inline styles stay allowed
  for KaTeX.

**Client.** The browser never sees the session (HttpOnly cookies). Every
state change echoes the CSRF cookie. A 401 renews the session once, with
concurrent failures sharing one renewal, then retries with the rotated CSRF
token. Refusals become plain limit messages: 402 credits (unverified, used
up, or breaker), 413 storage, 429 rate, 503 no model. `?next=` after
sign-in only follows same-site paths. Email-link tokens are dropped from the
address bar once read.

**Email links** use `STACKS_PUBLIC_URL`. Production refuses to start without
it, or with a non-https value, because a link built from the request's Host
header would let anyone mail a reset link to their own site. Development
falls back to the request's origin.

**Account API for the page:**
- `GET /api/account/usage`: typed `AccountUsageView`, covering this week's
  credits, reading-files tokens and cloud storage against the tier;
- `GET /api/account/keys/providers`: the providers an own key is used for,
  meaning the ones the tier routes to.

- `POST /api/auth/verification/resend`: a fresh confirmation link for the
  signed-in, unconfirmed account. The address is always the account's own.
  Earlier links stop working, and one email goes out per
  `verification_resend_seconds` (`configs/auth.toml`). Without it, an
  account whose first link expired could never use credits.
- `GET /api/courses/{course_id}/archive` (`editions/web/data_api.py`): the
  course as one `.course` file, the format the desktop imports. The owner
  check comes first; the file is built in its own temporary folder. A
  response that is sent or abandoned removes it; one the server never
  starts sending (or a killed process) leaves it for the next download's
  sweep of folders over an hour old;
  downloads are rate limited per account and IP (`export_per_minute`). `.course` import is not mounted on web: an
  archive is untrusted input and has no plan-aware bound yet.

**The study workspace (2026-12-01).** The web app has the desktop library's
pages for everything the web API serves: library overview, course workspace
(streamed chat with source scoping, side panel, sources, assessments,
artifacts, memory), source viewer, artifact pages, practice, flashcards,
mind maps, cold probes, progress, the study assistant, search with the
command palette, and trash.
- **Copies, same paths.** `apps/web/src/lib/{stores,components,utils}` holds
  copies of the desktop's files at the same relative paths, with their
  behavior tests. They differ only where the browser does: exports are
  downloads, the plan picks the model, plan refusals render as limits, and
  desktop-only features are absent. Until the copies move into a shared
  package, a fix lands in both.
- **Web only:** `/today` (the cross-course study queue and dated work, from
  `GET /study/queue` and `GET /assessments/upcoming`), a keyboard shortcuts
  sheet, and pasting a note as a source (a Markdown file made in the
  browser, uploaded like any other).
- **A page's place survives links and Back.** A page that keeps its place
  (course tab and chat, assistant thread, search text) writes it to the
  address and to `page.state` with `replaceState`, and starts from
  `placeParam` (`$lib/utils/navigation`): `page.state` first, then the
  query. SvelteKit's `replaceState` is shallow, so Back navigates to the
  entry's original URL and restores only `page.state`. The app layout
  re-creates the page on a link or palette hit to another query of the open
  path, and on any Back/Forward within it (`reopensPage`). URL-sync effects
  read the address untracked, so a navigation can't re-run them on the way
  out. When drafts must save before leaving, Back/Forward is replayed with
  `history.go` (after SvelteKit's own undo lands), not `goto`. `apps/web/e2e` checks all of this in a browser
  against a mocked API (CI's `web-app` job). Both apps use the same files.
- **Browser state belongs to one account.** Recents, panel layouts, the
  assistant panel's thread and unsaved-edit recovery are wiped on sign-out
  and when a different account signs in (`src/lib/localState.ts`). Sign-out
  leaves a "signed out" owner marker, so anything an unloading editor writes
  after the wipe is wiped at the next sign-in, and ends with a full page
  load. Storage that throws is treated as empty.
- **The assistant knows the edition's pages.** `open` (`assistant/tools.py`)
  sends "settings" to `/account` on web, offers `/today`, and has no course
  browser there.
- **Large course downloads stream.** Up to 25 MB stored, the archive is read
  in the page so a refusal shows as a message; larger courses go to the
  browser's downloader after a cheap course read renews the session.

**Locally:** `python -m scripts.serve_web` runs the API, the built app and
the worker on :8001. It keeps data under `runs/web-data`, uses a dev
encryption key there, and prints email links to the console.

## 11. Build and release

`scripts/build_desktop.py` is the supported installer path:

1. PyInstaller freezes the backend, configs, SQL, encoders, and Office pane.
2. Tauri builds the static frontend and Rust shell with the locked Cargo graph.
3. Tauri creates the native installer set: NSIS on Windows, DMG on Apple
   Silicon macOS, and AppImage plus deb on x64 Linux.
4. The script fails unless every expected installer appears exactly once.

`scripts/set_version.py` updates the backend, Python package, frontend package
and lockfile, Rust package and Cargo.lock. `tests/test_version.py` verifies the
manifests agree and the changelog has the version.

CI on every push and pull request runs the shared core and the web edition's
checks on Linux x64: Python tests, Ruff, mypy, Postgres, the web app. A
version tag runs the full gate (adding the desktop's API types, Svelte
diagnostics, Office.js checks, frontend build and Rust clippy) on Windows x64,
Apple Silicon macOS and Linux x64, then builds each system's installers into
one draft release with signed update files and `latest.json`. Installed copies
check the newest published release and update themselves
(`src-tauri/src/updater.rs`, docs/desktop-updates.md).

## 12. Adaptive practice and student memory

Migration 008 stores immutable suites, complete sessions, answer-key corrections,
distilled COURSE observations, experiments, teaching events, and CORE method
observations. `student_model/learning.py` owns practice writes and selection;
`student_model/inspection.py` derives COURSE targets and CORE observations
without writing learning evidence. Both use `common/queries/learning.sql`;
`configs/learning.toml` versions the policy.
`course_memory.refresh` remains the only writer of the COURSE focus node and
reads inspection results without importing the practice write service.
`student_model/research.py` proposes tentative checks through the chosen provider.
`PracticeSession` and `Quiz.svelte` handle library and artifact tests.

Migration 011 adds cached question help and editable content feedback.
`student_model/practice_support.py` owns these independently of capability and
CORE writes. Help uses the quiz's saved question/source snapshot and follows
its live originating chat's model choice when available, otherwise the default
interactive provider. Saved help retains model/prompt identity.

### Student experience

A generated or saved multiple-choice quiz opens a server-owned test suite.
Every question must be answered before submission. A single transaction stores
all answers, help flags, source snapshots, and observations. A retry reuses the
same submission ID; conflicting responses cannot overwrite the original attempt.
If saving cannot be confirmed, answers stay available for retry and results are
not announced as persisted. Reloading and reopening the same test restores its
latest completed session. The Memory tab can reopen any historical session.

Seeing answers changes the evidence: a retake is recorded, but previously
revealed questions cannot raise proficiency. The backend detects repetition even
if the page reloads or the student unchecks the help box. A fresh independent
problem supplies new evidence. Fingerprints ignore option order and answer keys.
They detect exact question reuse, not every semantic paraphrase.

The tutor adapts quietly. Students can optionally inspect COURSE capabilities,
tentative experiments, complete sessions, and CORE teaching observations. An
incorrect or ambiguous question can be excluded immediately, then its key
reviewed against the stored source text. Corrections re-evaluate observations
and existing CORE outcomes without rewriting original answers or suite content.
Experiments that depended on the changed key reopen for a fresh check.

**Hint** is available before complete-test submission. Its versioned prompt
receives the question and cited passages, without options or the answer key,
and asks for a short reasoning question. Exact option echoes of three or more
words are withheld, and so is a required point of two or more words. Semantic
answer leakage still requires evaluation. Successful help
is committed before delivery. Its question fingerprint marks subsequent answers
assisted even after reload, a new attempt ID, or an unchecked help box. Generating
help does not itself create a capability observation or teaching-method success.
Submission waits for an active hint; expired claims cannot deliver a late hint
after submission. Failed/withheld help can be retried and creates no help evidence.

**Explain** requires a completed session and uses its selected answer plus the
current corrected key. Excluded questions get a separate concept-explanation
prompt with the key withheld. An excluded short answer omits the expected
answer and the required points from that prompt, not only the multiple-choice
key. Cache identity includes the current assessment;
a key changed during generation invalidates that reply. Both help types cite
only that question's saved passages. Valid declared source numbers receive
visible citation markers when the model omits inline markers; invalid numbers
remain rejected. Source text is inspectable beside the reply. Neither citations
nor option-echo checks prove factual or pedagogical quality.

**Good content / Bad content** rates each question, hint, or explanation
separately, with an optional reason. One editable vote per suite/question/target
prevents repeated clicks accumulating weight; generated-help votes retain the
specific output identity. Votes can be removed and survive reload. They never
change scores, correct a key, create a student weakness, or update CORE methods.
Flagging an incorrect/ambiguous question remains a distinct assessment action.
Future library quiz prompts receive at most six recent course-scoped opinions
in a bounded, untrusted context, excluded when their cited sources fall outside
the selected material. Opinions are weak clarity/quality signals, not truth or
instructions; no numerical preference score or global promotion is inferred.

Deleting a raw session retains distilled observations and their evidence.
Forgetting a capability removes its COURSE observations and associated experiments;
forgetting a teaching method removes its CORE observations. These are distinct
controls. Future practice can supply new observations. Purging a course preserves
its course-memory keepsake and shared CORE observations. Course export/import
includes suites, sessions, corrections, experiments, distilled observations,
ready help, and content ratings,
with remapped source/suite/run links. It does not export global CORE preferences
or count imported outcomes again toward CORE.
Help/feedback IDs are remapped on import. Full and partial backups retain these
records; heavy backups omit help history and ratings along with learning memory.

### COURSE estimates and practice policy

Each known topic has five separate capability records: recognition, explanation,
application, counterexample, and transfer. Untested capabilities are **Unknown**,
not 0. Multiple-choice questions tagged explanation or transfer are still
multiple-choice evidence, not proof of independent explanation or transfer.

`configs/learning.toml` versions the baseline. Scores use weighted accuracy on
fresh questions: independent evidence has weight 1, assisted evidence 0.25, and
revealed repeats have no effect on the estimate. Evidence caps limit unsupported
certainty: assisted-only success caps at 40; 1 independent item at 60; 2 at 75;
3–4 at 85; 5–7 at 95; 8 or more can reach 100. A score of 100 therefore requires
both adequate independent evidence and perfect weighted accuracy. These numbers
are provisional policy choices, not calibrated probabilities or grade predictions.
Counts, dates, answer outcomes, and source snapshots remain inspectable.

Automatic broad practice has at most two weak-area/experiment questions and one
strong-area maintenance question. Weak areas below 60 have a one-day cooldown;
areas at 90 or above become eligible for maintenance after fourteen days. Fresh
questions about other supported topics provide coverage. Explicitly requesting a
named topic overrides the automatic focus restrictions; revealed duplicates
remain filtered. The selection code enforces these limits after generation, so
a model ignoring the requested quota cannot silently drill the same weakness.
If no fresh supported questions remain, generation declines honestly.

Course focus follows the student through source changes, but selected sources
control eligibility and factual claims. Old evidence does not license facts
from an excluded source. Focus is fenced as student observations, never supplied
as authoritative course material or behavior instructions.

### CORE observations and experiments

CORE uses four fixed presentation approaches: step by step, worked examples,
analogies, and diagrams/comparisons. An explicit preference wins. Otherwise the
baseline compares fresh unassisted outcomes and periodically tries a less-tested
approach. Evidence includes the preceding teaching context when available.
Success after a method is an observation, not proof of causation; unequal
question difficulty and sparse samples remain unresolved. The library, companion,
and Office answer paths apply the presentation preference. Recorded interactive
test sessions currently live in the library and saved-artifact practice UI.

Eligible saved chat exchanges can propose up to two tentative checks. Short
ordinary questions are skipped; longer messages or expressed confusion are
eligible for background research. The researcher uses the conversation's chosen
provider, the ordinary model-call seam, and fenced student/source text. The app
requires an exact student quote and valid cited passage numbers. Chat alone never
assigns a capability score or establishes a teaching preference.

A course has at most twelve active experiments, with one per topic/capability.
They expire after forty-two days. Only a fresh unassisted answer can check one;
a successful check resolves the scheduled experiment, while a miss imposes a
one-day cooldown and three unsuccessful checks retire it. Resolving an experiment
is not declaring mastery. Correcting its supporting question reopens it. Research
failure leaves the already saved reply and practice records intact.

## 13. Companion document assistance

The companion assists work in another application using course evidence. Its
primary object is a saved work session, rather than a smaller course chat.
`/api/companion/courses/{course_id}/work` and migration 009 own these records.

### Connections and scope

Create a session in a course and classify it as a paper, slides, practice
material, or a reference. Connect a document file, paste its text, choose a
Windows application window, or publish a snapshot from the Office task pane.
Documents and conversations persist in SQLite and travel in `.course` archives.
Office connections now refresh when message composition begins; files and pasted
text refresh explicitly. Section 14 describes direct readers and platform setup. Every reply names the
snapshot revision it used; refreshing does not retroactively rewrite replies.

The Office action shares live Word body text, worksheet cells/formulas, or slide
text frames across the document, with declared omissions. Compressed packages are
a capability-gated fallback for Word/PowerPoint. File reads
support PDF, DOCX, PPTX, XLSX, Markdown, CSV, and UTF-8 text, with a 20 MB limit.
Image-only PDFs are declined rather than represented by empty page labels.
Explicit PNG/JPEG screenshot upload provides a partial OCR fallback on both
Windows and Mac with the configured image-capable provider.

Windows capture enumerates visible, non-minimized external windows. The student
chooses one; the reader verifies its handle, process, and title before reading.
It reads accessibility document text where exposed. Otherwise it asks the
application to render its window and uses the configured image-capable model
for OCR. It does not sweep the whole desktop or continuously observe apps.
Timeouts run in a separate hidden process; the capture helper is bundled with
the backend. Unsupported platforms use Office, files, or paste.

Accessibility and window pixels cannot prove that all off-screen pages were
read. Those captures are marked partial and their text can be inspected. This
is not yet a universal live Google Docs integration. A canvas editor may expose
little text or fail to render. A file export is the reliable fallback.

### Memory contract

Working documents are untrusted student material, not course evidence. An
incorrect assertion in a paper, a quotation, or a question inside a worksheet
must not become course knowledge or an observation about student capability.

All four session purposes save raw work only. Review, explanation, source lookup,
summary, and proposed edits write no learning observations, experiments,
teaching-effectiveness records, preferences, or practice scores. CORE preferences
may guide presentation; they are read without being inferred from the document.
Formal scored attempts continue through the separate complete-suite practice
API. A practice worksheet is not automatically an independent test attempt.

This intentionally conservative first version does not infer what is important
enough for permanent memory. Future explicit feedback or assessment events need
their own evidence contract; switching a session purpose must never implicitly
promote its contents into memory.

### Assistance and evidence

Find references returns exact stored course passages with their filename and
locator, without asking a model to invent a quote. Copying the passage is
separate from copying the response. Other actions use a fenced prompt that
separates the draft, selected passage, prior conversation, and current course
evidence. Source numbers are validated. Course-based reviews, revisions, and
explanations must cite at least one provided source. This checks references,
not the truth of every generated inference.

The entire extracted text is retained. For long documents, bounded sections
are selected by overlap with the request, including relevant material at the
end of the document. The response exposes included section numbers and whether
all captured text fit. A partial context is not a whole-document review.
Multi-pass whole-document analysis and semantic section selection remain open.

### Essay critique

Essay critique is a separate work action, `critique`, for a paper session. It
comments on the student's draft. It does not write, rewrite, complete, or
submit the essay, and the model schema has no replacement text. Review draft,
suggest an edit, explain, find, and summarize are unchanged.

The critic score is an integer from 10 to 100, default 50, remembered on the
session and recorded on each pass. It sets how hard the reviewer pushes, not a
grade. Score 10 reports only a problem that would change the draft. Score 50
is a strong reviewer. Score 100 is severe about grounded gaps. The finding cap
is `round(2 + (score - 10) * 6 / 90)` (2, 5, and 8 at those anchors). The cap
is a maximum. A pass with no findings is valid. The student chooses one of
seven essay kinds; the default is argumentative. Creative and reflective
findings cannot name a fallacy.

Up to two indexed chunks whose source type is syllabus are reserved inside the
source budget, even when other chunks rank higher. Other indexed material fills
the rest of that budget. If no syllabus passage is supplied, the pass says so
and must not invent assignment rules. A course finding has to cite a supplied
passage. A craft finding must not invent a citation. Quotes have to be exact
substrings of the connected draft. Migration 023 stores the score and essay
kind. Changing either patches the session, so the course Critic tab, the
companion, and a later Word pass share them.

Each new pass compares earlier quotes to the current snapshot before the model
call. A quote still in the draft is still open and must not be reported again
as new. A quote that is gone was edited, which does not mean the problem is
solved. The reply names the sections it actually read. **Critique unread
sections** prefers sections the latest critique did not include. One model
call per pass. A critique writes no learning row.

The course page Critic tab and the companion show the same controls for a
paper. The Word task pane does too. Excel and PowerPoint do not. The Word
result has an empty insert payload, and Insert and Replace are not offered.

Proposed edits are shown for inspection and copying. This baseline does not
apply companion edits directly to arbitrary external applications. Existing
Office insertion controls are separate from the new connection action.
Reviews must identify exact passages from the supplied draft. Revisions must
return an exact original passage, replacement wording, and an explanation;
critique alone, invented passages, empty replacements, and unchanged wording
are rejected. A selected passage limits both actions to that passage. The
replacement can be copied separately. These checks establish what the model
is reviewing or editing, not whether every judgment is correct.

### Persistence and concurrency

Migration 009 adds `work_sessions`, immutable `work_documents` revisions, and
idempotent `work_turns`. Document updates require the expected revision. Model
calls run outside write transactions; saving rechecks the revision under the
SQLite writer lock. A changed document yields a conflict rather than an answer
silently attached to the wrong snapshot. Request IDs make confirmed retries
idempotent. Pending requests are retained locally for retry; failures do not
pretend a response was saved.

Course changes isolate drafts, selections, and visible answers. The companion
refreshes course and session metadata on focus and every ten seconds while
visible. It fetches the active session again only when its update timestamp
changes. Closing the window loses neither saved snapshots nor confirmed turns.
Unsubmitted question drafts and paste forms are not yet durable.

Deleting a work session removes its snapshots and turns. Course sources and
learning memory are independent. Course purge cascades work records. Import
remaps session and request IDs and citation links, and clears external window
identities so an archive cannot reconnect itself to an unrelated application.
Missing source mappings preserve the embedded quote but clear its live source
link and assign new snapshot IDs. The interface labels these archived passages.
Missing retrieval traces are cleared instead of inventing a trace that does
not exist. Imported replies must match their recorded document revision.

## 14. Live Office document readers

`office_addin/live.py` owns the broker; `common/schemas/office_live.py` validates
its API contracts. The pane's `public/live-pane.js` and `public/readers/` connect
to `WorkCompanion.svelte` through the Office and companion APIs. Platform setup
uses `office_addin/windows.py` or `office_addin/macos.py`.

### Student flow

Connect Office in Settings, open the Stacks pane in the document, select a course,
and press **Connect whole document to companion**. In Word, **Critique essay**
reads the open document, publishes that snapshot, and reviews it. The score
and essay kind are stored on the session, and the pane shows the findings.
That result has nothing to insert or replace. Excel and PowerPoint do not
offer critique. Select the saved work
session in the companion and keep the Office pane open. The first nonempty input in the
question or focused-passage field requests the current document. Further typing
shares that request. Action buttons wait for it before constructing the question
and its snapshot revision. Actions without typed text also request a refresh.

Refresh runs once per composing cycle, not on every keystroke. **Refresh from
Office** explicitly starts another check. Replies retain their original revision.
Identical document text and metadata preserve revision, capture time, and session
update time; changes append one immutable snapshot. A focused passage that changed
is flagged. There is no automatic edit application to the external file.

If the pane closes, reading fails, or the deadline expires, the typed message stays
in place and no model question is sent. The student can retry or explicitly use
the saved snapshot. That choice is shown and resets after the answer. Saved pending
answer requests retry their original revision without requesting another document.
Switching courses or work sessions prevents old refreshes altering the visible
session. A manual reconnect fetches the current saved revision; a deleted session
or a different connected identity starts a new session instead of overwriting it.
Untitled Office documents have a distinct in-memory identity per pane lifetime.
Reopening an untitled pane needs a new connection; saved URLs retain session lookup.

### Reader scope

| Host | Direct read | Explicit omissions |
| --- | --- | --- |
| Word | Main body through WordApi 1.1, including text outside the visible page and table text exposed in the body | Headers, footers, notes, comments, images, non-body regions |
| Excel | All worksheets in order through ExcelApi 1.4, including hidden sheets; absolute cell addresses, raw values, displayed text, and formulas | Charts, images, pivot semantics, formatting, content beyond configured cell/sheet/character limits |
| PowerPoint | All slides in order through PowerPointApi 1.4; slide IDs/numbers and supported text frames with shape IDs/names | Speaker notes, groups, tables, charts, SmartArt, images, unsupported content and configured limits |

All three direct captures are marked partial. They traverse the document rather
than just the active selection, but do not claim to extract every document object.
Excel reads values-only used-range bounds to avoid formatting-inflated grids and
fetches bounded rectangles; each failed batch is isolated so later sheets can still
be read. PowerPoint isolates shape and slide failures. Repeated warnings are bounded
and aggregated, with scope/limit warnings retained. Labels alone cannot constitute
a readable deck or workbook. The readers never write through Office APIs.

Policy lives in version 2 of `configs/companion.toml`: 300,000 characters,
20,000 rectangular cell reads, 100 worksheets, 500 slides, and 5,000 shapes;
Excel chunks are at most 100 by 20 cells. A refresh has a 25-second deadline.
Large documents or slow hosts may need smaller sessions or exported files.
Excel and PowerPoint take several host reads, not an atomic Office save/version.
Editing the document during capture may produce mixed-time content; the snapshot
is inspectable. Native document-change events/atomic-version checks remain open.

If direct reading is unavailable, Word/PowerPoint may use the existing compressed
package reader when the host advertises that requirement. Excel does not depend
on compressed-file support. Files/paste remain available on both platforms.
Explicit PNG/JPEG screenshot upload validates size and pixels, uses the configured
OCR provider only on upload, and marks all results partial. Off-screen content and
image transcription accuracy are never implied. Existing Windows window capture
is still available; automated Mac window capture is not implemented.

Google Docs, Sheets, and Slides can be loaded through their exported DOCX, XLSX,
PPTX, PDF, CSV, or text files. A live Google connection is not implemented; it
requires a separate browser/API authentication and document-identity design.

### Connection and storage boundaries

`office_addin/live.py` holds an in-process locked broker shared by the desktop API
and local Office HTTPS host. Connection UUIDs bind course, saved work session,
host, and explicit external identity. The Office pane polls lightweight commands
every second; it does not continuously send document contents. Heartbeats expire
after 15 seconds unless a refresh is still within its read deadline. Connections
are bounded, replaced when another pane connects to the same session, and cleared
on Office disconnect/backend shutdown. They are never exported or imported.

Repeated refresh requests coalesce. Completions validate request/pane/document
identity and the expected saved revision under the SQLite writer lock. Timed-out,
replaced, wrong-course, and stale completions cannot change the document. Reading
and OCR happen outside write transactions. `/office` endpoints require the existing
Office token when configured; desktop endpoints require the desktop app token.
Completed refreshes are idempotent and held briefly for polling/retry.

Document reads create only raw work snapshots. No source ingestion, capability
observations, experiments, CORE preferences, practice runs, or scores are written.
The existing tutor evidence boundary still fences student text separately from
course sources. This change does not fix the previously documented generated-advice
quality problems; no generation prompts changed.

### Mac setup and verification limits

Windows uses the existing per-user registration and certificate paths. Mac detects
installed Office apps, copies only Stacks' manifest into each app's user `wef`
directory, and manages its certificate in the user's login keychain. Commands use
argument arrays and deadlines, validate IDs/thumbprints, and never use sudo or
the system keychain. Disconnect removes only Stacks' files and exact certificate
plus its user trust settings. The implementation follows
[Microsoft's Mac sideload paths](https://learn.microsoft.com/en-us/office/dev/add-ins/testing/sideload-an-office-add-in-on-mac)
and [Apple's security command definitions](https://github.com/apple-oss-distributions/Security/blob/main/SecurityTool/macOS/security.c).
Restart Office and find Stacks under Home → Add-ins if its ribbon button is absent.

### Verification boundary

Office.js reader tests mock hosts. Broker/API tests use isolated SQLite; Mac
setup tests fake commands and do not touch keychains. Screenshot tests fake OCR.
Browser fixtures exercise refresh, revision, offline recovery, reload, and course
isolation with simulated Office commands and model replies. These establish
application contracts, not real Office behavior, OCR accuracy, or model quality.
`DECISIONS.md` records open design decisions. No automatic companion edit application, live
Google connection, or automatic Mac window capture is implemented.

## 15. Source graph and migration

SQLite is the sole storage engine. Parent foreign keys and passage order produce
`contains`/`next` links; `graph_edges` stores bounded inferred similarity pairs,
with model and algorithm version. A source refresh scores only that source's
vectors against its course, in blocks, keeping at most the configured neighbors
per scored row. This bounds retained edges; a full rebuild still has quadratic
scoring cost and needs larger-course measurements. No separate graph engine,
cluster hierarchy, concept extractor, TOC store, or prerequisite graph remains.

`GET /courses/{id}/graph` accepts source scope and serves the source browser.
Generated mind maps remain versioned study artifacts with original evidence;
Explain/Quiz use the same retrieval boundary. Their drawn positions and colored
branches do not claim to be the stored similarity graph or exhaustive coverage.

Migrations 014–017 add passage revisions/windows/parents and integrity/provenance
guards, then retire TOC, concept, memory-object and dependency stores. Existing
concept/note content and evidence become inspectable legacy-annotation artifacts,
eligible for optional lookup only. Existing original passages, learner history
and course-memory records remain. Historical TOC trace IDs survive in legacy
trace metadata. Old sources remain searchable until replacement publication.
Retired Office file/operation metadata is retained in artifact provenance during
the immutable migration-012 rebuild, instead of failing on extra version columns.

Indexing and graph browsing write neither COURSE proficiency nor CORE behavior
preferences. A registry prompt offers tentative background review/practice when
appropriate; a suggestion is not a capability judgment. No prerequisite edges
or inferred dependency chains are stored. Reduced backups omit vectors and
similarity edges and rebuild them after recovery; citation passages remain.

## 16. Reliability contracts

Text input streams through a configured decoded-byte limit, recognizes Unicode
BOMs and rejects binary signatures. Broken PDF font digits are never guessed;
low-quality pages request OCR ahead of blank pages. OCR keeps page identities and
uses bounded batches: four pages, eight million pixels per rendered page and twelve
million bytes of encoded request images by default. Ambiguous separators leave
pages unresolved; failures preserve usable mixed-PDF text and record warnings.
Stored PDFs and Office documents use bounded seekable streams. Generic upload
MIME types are resolved from the filename, and a successful reindex corrects
an older misclassified source. Spreadsheet formulas are retained with their
cached values when available. Missing cached values are marked in the text.
Successfully recognized pages are checkpointed by source, OCR route, prompt and
render settings. A retry picks up remaining pages. A complete publication clears
the checkpoints, and reduced backups omit them. Pipeline 6 / structured-v4
normalization precedes locator offsets. Blank passages are skipped during encoding
and publication. Sources must be reindexed to receive those normalization changes.
Ingestion claims one source at a time, heartbeats long stages and records retry
and failure history. Late failure cannot replace an already published index.
Course export verifies original source hashes and discards the partial archive
if stored bytes differ from an upload.

Citation validation and renumbering share a parser for compound/range markers
that excludes literal Markdown code. Workspace options and sheet cells are
checked too. Quotes retain verified passages and reconcile their markers.
Answers keep `material_chunk_ids` as the full numbered evidence space and
`chunk_ids` as the actual cited subset, including accepted workspace declarations.
Saved quiz/map/material and export flows use the numbered space; learner evidence
uses the cited subset. Explicit empty citation metadata differs from a legacy trace
without attribution. Portable archives remap both spaces without changing slots.
Edits retain existing cited material, including beyond the normal retrieval cap.
These checks establish provenance/structure, not factual entailment.

Explicit numeric or one-through-twenty quiz counts set the generation schema's
count within the existing 20-question workspace limit. Verified repairs are not
clipped to three. An incomplete requested suite is withheld with an honest count;
it does not become a practice suite. Title-only documents/decks are withheld.
A quiz whose questions were all filtered out is not stored as a teaching event,
and that message cites no passages. Asking for a quiz, slides, or study guide
"from my notes" is that artifact; "give me the notes" still retrieves uploaded
notes. A proposal that changes a quiz shows the questions, and a quiz edit keeps
short-answer fields, topic, and capability.

Exam-style practice sits on the Artifacts tab beside mind maps. A student uploads
a PDF or photo of a quiz or exam. Stacks reads that file for topics, difficulty,
and question formats, then writes new questions from retrieved course passages.
The upload is not stored as a source, its text is not kept on the artifact, and
its original questions are not answered. Generated prompts, stems, options,
expected answers, and required points that repeat a six-word run from the upload
are dropped or removed; a copied explanation is cleared and a copied topic is
replaced. A nested part keeps the parent item's sources, topic, and explanation
when the part omits them. A scanned PDF page that cannot be read is skipped
instead of failing the upload. A photo that Pillow refuses as a decompression
bomb is rejected, and that check does not change Pillow's process-wide limit.
Multiple choice stays an index match. Short answers, including parts that share
one stem, are correct only when every required point is covered: its content
words appear, a one- or two-digit number in the point matches, any "no" or
"not" in the point appears, and a "no" or "not" in the three words before a
match does not flip a positive point. The same check decides whether a new
exam-style point or expected answer is grounded in the cited passage. Hint and
explain see that shared stem. A paraphrase that drops those source terms is
incomplete.
Points are checked mechanically, without a model judge. Question quality here is
structural: citations, grounded points, and overlap with the upload. A live model
evaluation of these questions has not been run.

Study sheets route to documents. Budgeted whole-unit output recovery is implemented
(§8); long-material splitting/checkpoints remain planned.
Unknown models still use the default allowance without invented larger ceilings.

Prior teaching evidence must come from the quiz's own conversation, not another
chat sharing sources. Migration 021 invalidates unsupported associations in
retained historical practice suites and observations, preserving answers,
capability evidence and the discarded association for inspection. Valid ordered
same-conversation associations survive. This does not repair purged suites whose
origin can no longer be inspected.

Provider connections, user-model catalog mutations and conversation sequence
allocation serialize their read/write operations. Model catalog IDs are selected
inside the write transaction; hashing/network work happens beforehand. A failed
OS keychain read is distinct from an absent key; desktop/Office APIs return an
actionable 503. A machine with no keyring backend has no saved keys, so
provider settings still load and local models stay usable. SQLite and the OS credential store remain separate resources.
Migration 020 records usage locality and excludes known local calls from cloud
totals. Each HTTP completion records reported usage before output validation or
a retry; budget checks remain a soft stop, not concurrent spending reservations.

Model files use ID/hash-specific paths; reused files and completed downloads are
hash checked, resumed ranges validated and verification caches use nanosecond
file fingerprints. Office package expansion, XML declarations and incoming
request bytes are bounded. Slides/worksheets follow authored relationships;
speaker notes follow their slide relationship, with unlinked notes labelled
uncertain. Snapshot coherence during an actively edited Office read remains open.
Archives stream retained sources and reserve export names without overwriting.
Source similarity refresh scores the configured model/dimension cohort before
atomically replacing course edges; inbound top-k relations survive source updates.
Scoring failure preserves the prior graph, and an empty valid cohort clears stale
edges. CPU cost is O(n²) per refresh; score memory is bounded by row blocks.

Office renewal stages a candidate certificate cohort before changing live files.
One lifecycle lock coordinates status, connect, disconnect and shutdown; failed
steps compensate registration, trust, files, intent and the previous host. Pending
trust cleanup retains public CA/thumbprint identity and is inspectable/retryable.
Native fault behavior remains to be verified.

Course-route changes remount bound stores. Pending Enter reports an unsent chat
draft; exports report their actual path. Native destinations are chosen and written
inside the shell, with replacement confirmation and file-change checks; arbitrary
API write paths are rejected. The backend supplies cited file bytes. Workspace
exports include the current draft and original provenance without adoption or
learning writes; CSV exports include a source legend. Browser development exports
reserve names in the configured export folder. Confirmation dialogs cycle keyboard focus
and restore it on close. Flashcard edits reset study order/review marks rather than
applying stale indices to new content. Native lifecycle source fixes remain
uncompiled in this pass; semantic and installed-platform acceptance remains
open. Backend startup/restart failure has an explicit retry path, and slow
shutdown/readiness waits run outside the shell's short backend-state mutex. API
connection generations reject stale credentials/ports after library activation.

## 17. Study assistant

The Assistant page is a chat over every course at once (`src/backend/assistant`,
`/assistant/*`, migration 028). Course chats answer from one course's material;
the assistant works one level up: deadlines, grades, practice results, plans,
search across courses, and a notebook of what it knows about the student.

**Turn.** `loop.run_turn` builds a briefing (notes, courses with their next
deadline, the thread's rolling summary and last two exchanges), then runs at
most `MAX_TOOL_STEPS` (3) decide-and-act steps plus a final reply step. Each
step is one call of the `assistant` task returning
`{"calls": [{"tool", "ref", "arg"}], "reply"}` under a strict JSON schema;
up to three calls run per step. The final step's schema has no `calls`, so
the model cannot spend it on a tool. Small talk goes straight to that schema.

**Router.** `router.route` runs what a request's wording plainly asks for
before the first call: `plan`, `due`, `grades`, `progress`, an explicit
"remember that …", and, for a content question about one named (or the only)
course, a direct hand-off to that course's tutor. Measured with MiniCPM5 2B:
without it the model answered a study-plan request with a question back,
claimed to have remembered something without calling the tool, and asked
permission instead of handing off. Routed lookups save a decide round; a
routed hand-off makes no assistant call at all.

**Tools** (`tools.py`). One flat call shape for every tool. Each declares
`material` (reads uploaded text), `writes` (changes the student's things) and
`terminal` (its result is the reply). Results are one line per item, with
short handles (`c1`, `s4`, `p2`, `a3`, `n1`, `handles.py`) in place of UUIDs
and snippets cut near 220 characters; `read` fetches more. `plan` is
deterministic: a day goes to whatever owes the most preparation per day
left, and anything due tomorrow that has had no day gets that day.

**Course tutor hand-off.** `tutor` posts the request into a per-thread,
per-course chat titled "From your assistant" (`assistant_course_chats`) and
returns that chat's answer as the reply. Citations, workspace items and
follow-up context stay with the course; the reply links to it.

**Safety.** Notes, courses, the chat and tool results are fenced as data; the
student's message follows the fence. Once a turn has read course material,
write tools are refused for the rest of the turn, so text in a file cannot
make the assistant save a note or add a deadline. Every reply records its
steps, changes and token use, and the page shows them.

**Notebook.** `assistant_notes`: at most 30 notes of up to 240 characters,
all in every briefing. A note goes under a course only when the student
named it; it is removed with the course. Past the cap the oldest
assistant-written note makes room; the student's own are never dropped.

**Prompt cache.** The instruction and tool list come first and never change;
tool results are appended last. A local llama-server reuses its cached prefix
from one step to the next.

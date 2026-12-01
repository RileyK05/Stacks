# AGENTS.md

This file is the working contract for contributors and AI agents on this project.
It is deliberately kept short and enforced. If it conflicts with a task, the task
should be questioned, not the file ignored.

## Project

Stacks is an academic assistant that accumulates a source-grounded course memory and a student
error model, then recommends what to study next. **A local-first desktop tool**
(Tauri app): one user per SQLite file on their own machine, a bundled
llama.cpp server running a small open model by default, and optional cloud
providers the user chooses. Encoders (embeddings, reranker) run in-process
on ONNX Runtime. See `docs/project.md` for the product plan and
`docs/system.md` for the current local architecture. Read them before making
structural decisions.

**Two editions are being built over this core** (2026-11-29): the desktop
app above, plus a hosted web app (accounts, Postgres, platform credits, cloud
sync of the courses a user chooses). The architecture, security rules and
phases are in `docs/plan-dual-edition.md`; the V1 task list, stop rules and
progress are in `docs/plan-v1-goal.md`. Until a phase lands, the desktop
behavior described here is what ships.

> The durable docs (this file, `project.md`, `system.md`, `notes.md`, and
> `DECISIONS.md`) all live in `docs/`. `notes.md` is an append-only
> decision/lessons log (never delete its entries). `DECISIONS.md` records open
> design decisions with tradeoffs. There is no separate work queue: fix
> outstanding bugs in place (green tests + the intended behavior) and record any
> lasting lesson in `notes.md`. Older decision records and plans were removed on
> 2026-09-25 and survive in git history; code and docs that cite "decision 0NN",
> `docs/decisions/` or `plan-local-first.md` refer to those
> (`git log --all -- <path>`).

## Golden rules

1. **Source grounding is sacred.** Every substantive answer, claim, or memory
   object must retain evidence links (source, locator). Never answer an
   uploaded-material question without showing sources.
2. **Inspectable over impressive.** Show what was retrieved, what was inferred,
   and why a concept is flagged weak. No opaque black-box scores.
3. **Evaluation is the center, not an afterthought.** No feature ships without a
   way to measure whether it regressed. Prefer boring, verifiable baselines over
   clever-but-unverifiable ones.
4. **The user owns their data.** On desktop, everything lives in their local
   database and data folder, and nothing leaves it unless they turn on cloud
   sync for a course. The default model runs on their machine; a cloud
   provider (their own key, or platform credits) is used only if they choose
   one, with a one-time disclosure. On web, an account's data is visible to
   that account alone. No auto-solving graded work.
5. **ML earns its role.** Begin with retrieval, structure, and simple baselines.
   Add models/fine-tuning only for a documented, versioned baseline failure.
6. **Destruction leaves a distilled record.** A deleted course sits in the
   trash for 30 days; its course-memory keepsake survives the purge. Never
   silently destroy evidence.

## Memory vocabulary (read before touching anything named "memory")

This section is the definition (it condenses the removed decision 007) and
wins over any other doc or code name:

- **User memory (root)** — per-user, lifelong, behavioral ("teach THIS
  person with visuals/analogies") + cross-course history. The ONLY layer
  that may change how the model behaves.
- **Course memory (child)** — per-course focus record ("what this student
  struggles with in THIS course"). One local user per database. Facts about
  understanding; never behavior instructions. Survives course deletion.
- **Course factual evidence** — exact original passages, locators, source
  parents, bounded search windows and inferred similarity. Shared course state,
  separate from student memory. `rag/` owns the passage store; legacy knowledge
  annotations are ordinary saved artifacts. TOC/concept/dependency stores are
  retired; do not rebuild a parallel factual or prerequisite-memory subsystem.
- **Student data** — raw private per-user records (attempts, mastery,
  chat). Separate subsystem.

If a task says "course memory," it means the child node above. The
`course_memories` table IS that node. The only COURSE focus write seam is `course_memory.refresh`;
source indexing never calls it.

## Engineering tradeoff

Code is cheap to write (LLMs generate it); rework and brittleness are expensive.
When a better engineering decision costs slightly more code, prefer the better
decision. Don't gold-plate — but don't pick a fragile shortcut just to save lines.
Prioritize correctness, clear seams, and future extensibility over brevity.

## Structure

```
configs/         # ingestion/retrieval/prompts/models/runtime/lifecycle configs (versioned)
data/
  raw/           # original course files — GITIGNORED
  processed/     # extracted text, chunks — GITIGNORED
  eval/          # eval questions + held-out sets (committed)
src/
  backend/
    ingest/        # parsing, locators, OCR, passage preparation/publication pipeline
    retrieval/     # shared passage retrieval, context, reranking + traces
    rag/           # coherent original passages, parents, windows, saved-material lookup
    graph/         # source containment/order and inferred passage similarity
    artifacts/     # typed content (notes/decks/schedules/quizzes), cited model edits, exports
    student_model/ # practice writes, read-only inspection, experiments and quiz help
    tutor/         # task framing, saved-chat context, grounded answers
    evals/         # answer eval harness (retrieval evals live in retrieval/)
    runtime/       # bundled llama.cpp server, model catalog, user GGUF models
    office_addin/  # connect Office: certificate, registration, HTTPS pane host
    office_reader/ # read-only Office text readers (package / OCR / scrape)
    api/           # FastAPI routers including companion, conversations, artifacts
    ports/         # what the core runs on: database, secrets, blobs, jobs, costs, Actor, Edition
    editions/      # adapters + app shape per edition (desktop = default; web = hosted)
    main.py        # ASGI app built from the active edition: the API at /api
    serve.py       # the backend process the desktop shell runs
    version.py     # app name + version (scripts/set_version.py)
    common/
      schemas/       # validated runtime contracts grouped by feature
      config.py      # .env loading + settings
      db.py          # the single SQLite connection seam
      migrate.py     # versioned migration runner
      migrations/    # 00X_*.sql, append-only, applied in order
      queries/       # named SQL blocks loaded via common.queries.get
      provider.py    # the single model-call seam (generate + embed + rerank)
      providers.py   # which endpoint serves which task class (user settings)
      model_profiles.py # per-model runtime and prompt limits
      archive_notebook.py # portable chat/artifact history + cited passages
      encoders.py    # ONNX Runtime embedder + cross-encoder (pinned, verified)
      prompt_registry.py  # prompt loading + untrusted-material fencing
      repos          # per-aggregate SQL callers (courses_repo, sources_repo, ...)
  office-addin/    # Office.js task pane for Word, Excel, PowerPoint (public/ is served);
                   # npm run check (Office.js types) + npm test; Office owns the file
apps/            # npm workspaces (root package.json + one root package-lock.json)
  desktop/         # SvelteKit + TS SPA; full library + optional companion
    src-tauri/     # Tauri shell: primary library, on-demand companion, backend
  web/             # SvelteKit + TS SPA for the hosted edition; built static, served at /
                   # src/lib/{stores,components,utils} mirror the desktop's paths (copies)
src/backend/sync/ # core: what syncs (tables.py), the engine, linking, one desktop round
packages/        # shared frontend packages (npm workspaces; never import an app or Tauri)
  ui/              # @stacks/ui: presentational components + tokens.css
  content/         # @stacks/content: sanitize/render model output, DocEditor
  api-client/      # @stacks/api-client: ApiError + createApiClient (pluggable auth)
tests/           # pytest; mirrors src/backend/ layout
runs/            # experiment + eval logs — GITIGNORED
docs/
  AGENTS.md      # this file
  project.md     # product plan
  system.md      # architecture
  notes.md       # append-only decision/lessons log (never delete entries)
  DECISIONS.md   # open design decisions with tradeoffs
```

Subsystem packages own their feature flows. Cross-cutting code
(Pydantic schemas, logging, config, DB access) lives in `src/backend/common/` to
avoid circular imports. Keep packages cohesive and imports acyclic. Backend and
frontend are separate codebases; frontend talks to backend only via its API.

## Conventions

- **Code style:** no comments unless they explain a non-obvious decision. Prefer
  self-documenting names. Follow existing patterns; match surrounding code.
- **Language:** Python. Use Pydantic for validated schema objects, especially
  anything persisted or crossing a boundary.
- **Database:** SQLite via raw SQL (no ORM), `:name` parameters. Queries live
  in `common/queries/*.sql`; schema changes are new numbered files in
  `common/migrations/` — never edit an applied migration (baseline: 001).
  Never hold a write transaction across a slow step (model call, parsing):
  SQLite has one writer.
- **Tenancy (migration 036, `system.md` § "Tenancy and sync metadata"):**
  - A query that looks up an aggregate root (course, assistant thread,
    note) by id, or that spans roots, filters `owner_id = current_owner()`.
  - A route touches children only after its root's owner-checked lookup.
    A streaming route does that check before the stream starts.
  - A query whose ids come from a model (assistant tools) checks the row's
    own `owner_id`.
  - A new table gets an `owner_id` column with its owner-default trigger
    and, if it syncs, change-log triggers.
  - A row validated into a strict record or a portable export goes
    through `db.without_owner`.
  - `tests/test_cross_tenant.py` must keep passing. It covers a new route
    automatically.
- **Two dialects (`system.md` § "Postgres"):** queries are written for
  SQLite and run on Postgres through `editions/web/postgres.py`.
  - A query the translator can't carry gets an override in
    `common/queries/postgres/`. `tests/test_postgres.py` names any that
    need one.
  - A new SQLite migration gets a Postgres twin with the same number in
    `common/migrations/postgres/`.
  - A test module that touches shared data opts in to both dialects
    (`pytestmark = pytest.mark.usefixtures("dialect")`).
  - The Postgres half needs `STACKS_TEST_PG_DSN` for a non-superuser role
    (set in `.env` locally).
- **Sync (`system.md` § "Sync and desktop sign-in"):**
  - **New tables must be classified.** A new table that a sync trigger
    logs must be added to `sync/tables.py` (key, order, parent, or
    device-only). `tests/test_sync.py` fails until it is.
  - **Device-local values stay out of sync.** A value that only means
    something on one device (a file path, a rowid) goes in
    `LOCAL_COLUMNS`.
  - **Never trust pushed data.** The hub never takes an owner, a column
    name or a table name from a push without checking it against the actor
    and the live schema.
- **Background work (`system.md` § "The web edition"):** a loop that spans
  owners enters `ports.actor.system_scope()` only to find its work, then
  binds the job's owner (`bind`) to do it.
  - Requests never enter the system scope.
  - A thread you start must run in a copy of the current context
    (`contextvars.copy_context().run`), or it acts for nobody, and on
    Postgres sees nothing.
  - Anything that deletes "what the database doesn't know about" (the
    orphan sweep) must run in the system scope.
- **Config:** tunable/versioned parameters in `configs/`, not hardcoded.
  API keys live in the OS keychain (`common/secrets.py`), never in files or
  the database; `.env` holds only optional development settings. System
  prompts live in `configs/prompts.toml` (versioned) — never inline prompt
  text in code; uploaded course text must pass through
  `prompt_registry.grounded_prompt` so it is fenced as untrusted data.
- **Models:** every model call goes through `common/provider.py` —
  `generate` (routed to the user's chosen endpoint, recorded in the usage
  ledger) or the in-process `embed_*` / `rerank_scores` seams. Every prompt
  or model change is measured with `scripts/eval_models.py`.
- **Contracts:** import schemas from their owning modules. Keep active runtime
  contracts, repository records and archive representations distinct; do not
  resurrect scaffolding for retired storage models. Free-string format fields
  remain extensible; feature-specific enums are validated where they are used.
- **No secrets:** never log or commit keys, tokens, or course materials with
  classmates' work. The repo is public: run
  `.venv/Scripts/python -m scripts.scan_secrets --staged` before every commit
  (`SECURITY.md`; CI adds gitleaks). Mark a deliberate fixture line with
  `scan-secrets: allow`.
- **Commits:** concise messages matching repo style; only commit when asked.
- **Design log:** record schema/design concerns and decisions in `docs/notes.md`
  (append-only; resolved items move to Closed with a date).

## Commands

Run from the project root, using the venv:

```
.venv/Scripts/python -m pytest                        # tests (fresh SQLite per test)
.venv/Scripts/python -m ruff check .                  # lint
.venv/Scripts/python -m ruff format --check src/backend scripts tests # formatting
.venv/Scripts/python -m mypy src                      # typecheck
.venv/Scripts/python -m uvicorn src.backend.main:app  # API only (browser dev, with npm run dev)
.venv/Scripts/python -m scripts.eval_models --help    # model bake-off / eval
.venv/Scripts/python -m scripts.build_desktop         # installer (src-tauri/target/release/bundle)
.venv/Scripts/python -m scripts.set_version X.Y.Z     # bump the version everywhere
```

These checks must pass before declaring work done. Tests never start
llama-server, download models, or read other apps' model folders.

Frontend: npm workspaces (`apps/*`, `packages/*`). Run `npm install` once in
the repo root; dependencies are hoisted into the root `node_modules`. The
web app's commands (`npm run check`, `npm test`, `npm run build`, `npm run
gen:api`) run from `apps/web/` (see its README); `python -m
scripts.serve_web` runs it locally. The desktop app's commands run from
`apps/desktop/` (see its README):

```
npm run check    # svelte-check typecheck/diagnostics (must pass)
npm test         # save/recovery, quiz assistance, map scope and retry behavior
npm run desktop  # the desktop app in dev (tauri dev; starts the backend)
npm run build    # static SPA into build/
npm run gen:api  # regenerate API types from the backend's OpenAPI schema
```

Office add-in (run from `src/office-addin/`):

```
npm run check    # Office.js API type-check
npm test         # pane bridge logic
```

A store, component or util that exists in both apps lives at the same path
under each app's `src/lib` (`system.md` § "The web app"). Fix it in both, and
keep the web copy free of Tauri and desktop-only API routes.

A page that keeps its place in the address (a tab, an open chat) writes it
with `replaceState(url, { ...page.state, <place> })` inside `untrack`, and
starts from `placeParam` (`$lib/utils/navigation`), never from
`page.url.searchParams` alone: Back restores `page.state`, not the shallow
address. `npm run test:e2e` in `apps/web` covers it.

`apps/desktop/src/lib/api/schema.d.ts` is generated from the backend — never
hand-edit it; re-run `npm run gen:api` after backend route/schema changes
(from a live backend, or `python -m scripts.dump_openapi` +
`OPENAPI_FILE=...`).

Eval harness (answer-side; `src/backend/evals/answer.py`, cases in
`data/eval/answer/cases.json`): run via tests or in code — cases have five
kinds (green_grounded / cold_probe / yellow_steer / red_refuse /
workspace_grounded), scorers are
mechanical, prompt version is stamped into every run log under `runs/`.

## Workflow expectations for agents

- Read `docs/project.md` and `docs/system.md` before making structural changes.
- Before writing code, look at existing patterns and reuse `src/backend/common/`.
- Core packages reach the keychain, database engine, stored files, jobs and
  metering only through `src.backend.ports` (`system.md` § "Editions and
  ports"). `python -m scripts.check_core_imports` must pass.
- Verify changes run and, where possible, pass tests + lint + typecheck.
- Never commit unless explicitly requested.


## Documentation lifecycle

- Keep the durable docs listed above as the long-term home. `system.md` owns
  implemented behavior; `project.md` owns product scope; `DECISIONS.md` owns
  open design decisions; `notes.md` is the append-only lessons/decision log.
  There is no work queue or duplicate issue backlog — fix bugs in place.
- Temporary task plans/reviews are allowed while work is active. On completion,
  transfer only lasting contracts and lessons into those existing docs, then
  delete the temporary file and fix current references. Do not leave a
  completed checklist, duplicate issue queue, or archive directory behind.
- Completion requires the intended behavior and relevant evidence, not merely
  green tests. Native/semantic verification gaps remain open after implementation.
  Unverified claims stay candidates until reproduced or cleared.
- Record a reusable lesson (a mistake worth not repeating) in `notes.md`. Do not
  keep a running bug ledger; a fixed bug lives on as its test and its code.
- Keep handoffs current rather than appending a new report for every pass.
  Existing dated notes are append-only historical records; append only concise
  consequential decisions/dispositions, not routine tool logs or repeated counts.

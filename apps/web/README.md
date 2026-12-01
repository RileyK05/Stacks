# Web app

The hosted Stacks web app: a SvelteKit + TypeScript SPA (Svelte 5 runes,
Tailwind CSS v4), built static (`adapter-static`, `fallback: index.html`)
and served by the web API process at `/`, with the API at `/api` (DE-05).
It shares `@stacks/ui`, `@stacks/content` and `@stacks/api-client` with the
desktop app and nothing else: no Tauri, no local models, no file system.

## How it talks to the server

Same origin, so there is no CORS and the session never touches script:

- **Session:** HttpOnly cookies set by `/api/auth/login` (`stacks_access`,
  15 minutes; `stacks_refresh`, 30 days, path `/api/auth` only).
- **CSRF:** every state-changing request echoes the readable `stacks_csrf`
  cookie in `X-CSRF-Token` (`src/lib/csrf.ts`).
- **Renewal:** a 401 renews the session once and retries; requests failing
  together share one renewal; a session that can't be renewed goes to
  `/login?next=…` (`src/lib/session.ts`). `next` only ever names a path on
  this site (`src/lib/next.ts`).
- **Limits:** credits, storage and rate refusals (402/413/429, and 503 when
  the server has no model) become a plain explanation and a link to the
  Account page (`src/lib/limits.ts`, `ProblemNotice.svelte`).
- **Email links:** `/verify?token=` and `/reset-password?token=` read the
  token once and drop it from the address bar (`src/lib/token.ts`).
- **Script policy:** a CSP `<meta>` with hashes of SvelteKit's own scripts
  (`kit.csp` in `svelte.config.js`). The server adds `frame-ancestors`,
  `nosniff` and friends (`src/backend/editions/web/spa.py`).

## Pages

`/register`, `/verify`, `/login`, `/forgot-password`, `/reset-password`,
`/desktop-signin`; signed in:

- `/`: the library (what is due, recent chats and study material, courses);
- `/today`: the study queue and dated work across every course (web only);
- `/courses/[id]`: the course workspace. Chat (streamed, scoped to chosen
  sources, with the side panel for quizzes, guides, decks, sheets and mind
  maps), Artifacts, Sources (upload, paste a note, weeks, reindex),
  Assessments (with `.ics` export) and Memory. Download saves the whole
  course as a `.course` file;
- `/courses/[id]/sources/[sourceId]`, `/artifacts/[artifactId]`,
  `/progress`, `/probe`: the source viewer, an artifact with its versions,
  cited edits and downloads, what has been measured, and the cold probe;
- `/assistant`: the study assistant (also the Ctrl J panel beside any page);
- `/search` (also the Ctrl K palette), `/trash`, `/account` (profile, this
  week's usage, own keys, change password).

## What it shares with the desktop app

The stores, components and their tests under `src/lib/{stores,components,
utils}` are **copies of the desktop's at the same paths**
(`apps/desktop/src/lib/...`), so the two can be compared file by file. They
differ only where a browser differs from the desktop shell:

- **Exports are downloads** (`src/lib/api/export.ts`); nothing is saved to a
  folder or revealed in one.
- **The plan picks the model.** There is no model picker and no "bigger
  model"; own keys are on the Account page.
- **No desktop-only features**: the companion, Office, the course browser,
  Canvas sync, essay critique, local models, backups, `.course` import.
- **Errors are plan-aware**: `ErrorBanner` shows a credits, storage or rate
  refusal as a limit with its action (`src/lib/limits.ts`).

A fix to a copied file belongs in both apps until the copies move into a
shared package.

## What the browser keeps

Recently opened courses, panel layouts, the assistant panel's open thread
and unsaved-edit recovery (IndexedDB) stay in the browser, for one account.
A browser can be shared, so `src/lib/localState.ts` wipes all of it on
sign-out and when a different account signs in; sign-out leaves through a
full page load so nothing stays in memory. Only the theme survives.

## Run it locally

From the repo root, with `STACKS_PG_DSN` in `.env`:

```bash
npm install                                    # once, at the repo root
.venv/Scripts/python -m scripts.dump_openapi --edition web
npm run gen:api --workspace stacks-web         # types from the two specs
npm run build --workspace stacks-web
.venv/Scripts/python -m scripts.serve_web      # http://127.0.0.1:8001
```

`serve_web` runs the API and the ingestion worker, keeps uploads under
`runs/web-data`, and prints email links to the console instead of sending
them. For frontend work, `npm run dev` here serves on :5174 and proxies
`/api` to :8001 (`API_PROXY_TARGET` overrides).

## Checks

```bash
npm run check   # svelte-check, must be clean
npm test        # sessions and limits, local state, and the copied store tests
npm run build
npm run test:e2e   # routing in a browser against the build, API mocked (e2e/)
```

`src/lib/api/schema.d.ts` and `auth-schema.d.ts` are generated and
gitignored: regenerate them after any backend route or schema change.

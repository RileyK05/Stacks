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

`/register`, `/verify`, `/login`, `/forgot-password`, `/reset-password`;
signed in: `/` (courses), `/courses/[id]` (Ask, Files with multi-file
upload and live indexing state, Study), `/search`, `/account` (profile,
this week's usage, own keys, change password).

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
npm test        # CSRF, session renewal, limits, next-path safety
npm run build
```

`src/lib/api/schema.d.ts` and `auth-schema.d.ts` are generated and
gitignored: regenerate them after any backend route or schema change.

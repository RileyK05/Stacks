import { createApiClient } from '@stacks/api-client/client';
import { goto } from '$app/navigation';
import { addCsrf } from '$lib/csrf';
import { createSessionFetch } from '$lib/session';
import type { paths as AuthPaths } from './auth-schema';
import type { paths } from './schema';

// Same origin as the page (DE-05): the session is an HttpOnly cookie the
// browser sends by itself, and nothing here can read it. Every
// state-changing request echoes the CSRF cookie; an expired session is
// renewed once and the request retried; a session that can't be renewed
// sends the user to sign in.

function origin(): string {
  return typeof location === 'undefined' ? 'http://localhost' : location.origin;
}

function cookies(): string {
  return typeof document === 'undefined' ? '' : document.cookie;
}

async function refresh(): Promise<boolean> {
  const response = await fetch(`${origin()}/api/auth/refresh`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'content-type': 'application/json' },
    body: '{}'
  });
  return response.ok;
}

function signInAgain(): void {
  const here = location.pathname + location.search;
  if (location.pathname === '/login') return;
  void goto(`/login?next=${encodeURIComponent(here)}`, { replaceState: true });
}

const sessionFetch = createSessionFetch({
  fetch: (request) => fetch(request),
  refresh,
  cookies,
  onExpired: signInAgain
});

const shared = {
  credentials: 'same-origin' as const,
  authorize: (request: Request) => addCsrf(request, cookies()),
  fetch: sessionFetch
};

export const api = createApiClient<paths>({ baseUrl: () => `${origin()}/api`, ...shared });
export const auth = createApiClient<AuthPaths>({ baseUrl: () => `${origin()}/api/auth`, ...shared });

/** A plain GET for bytes the typed client doesn't model (page images, the
 * calendar file). Same cookies and the same one-time session renewal. */
export function authorizedGet(path: string): Promise<Response> {
  return sessionFetch(new Request(`${origin()}/api${path}`, { credentials: 'same-origin' }));
}

export type Schemas = import('./schema').components['schemas'];

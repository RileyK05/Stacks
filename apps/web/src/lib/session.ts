import { CSRF_COOKIE, CSRF_HEADER, changesState, readCookie } from './csrf';

// The access cookie lives 15 minutes; the refresh cookie 30 days. When a
// request comes back 401, renew the session once (every request that fails
// at the same moment waits on the same renewal) and retry it. If renewal
// fails, the session is over: the app sends the user to sign in.
//
// The retry is a copy taken before the first send, because a body can only
// be read once. Renewal also rotates the CSRF cookie, so the copy gets the
// new token.

/** Requests whose 401 means "wrong credentials", not "session expired". */
const NO_RENEW = ['/api/auth/login', '/api/auth/refresh'];

export interface SessionFetchOptions {
  fetch: (request: Request) => Promise<Response>;
  /** Renews the session; true when it worked. */
  refresh: () => Promise<boolean>;
  /** The page's cookies right now (`document.cookie`). */
  cookies: () => string;
  /** Called once a session can't be renewed. */
  onExpired: () => void;
}

export function createSessionFetch(options: SessionFetchOptions) {
  let renewing: Promise<boolean> | null = null;

  function renewOnce(): Promise<boolean> {
    renewing ??= options
      .refresh()
      .catch(() => false)
      .finally(() => {
        renewing = null;
      });
    return renewing;
  }

  return async function sessionFetch(request: Request): Promise<Response> {
    const path = new URL(request.url).pathname;
    if (NO_RENEW.includes(path)) return options.fetch(request);
    const spare = request.clone();
    const response = await options.fetch(request);
    if (response.status !== 401) return response;
    if (!(await renewOnce())) {
      options.onExpired();
      return response;
    }
    const headers = new Headers(spare.headers);
    const token = readCookie(options.cookies(), CSRF_COOKIE);
    if (token && changesState(spare.method)) headers.set(CSRF_HEADER, token);
    return options.fetch(new Request(spare, { headers }));
  };
}

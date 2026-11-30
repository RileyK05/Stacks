// The double-submit CSRF token (security rule 7). The server sets a readable
// `stacks_csrf` cookie next to the HttpOnly session cookie; every request
// that changes state echoes it in `X-CSRF-Token`. Another site can make the
// browser send the cookies, but can't read this one to copy it into a header.

export const CSRF_COOKIE = 'stacks_csrf';
export const CSRF_HEADER = 'X-CSRF-Token';

const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

export function readCookie(cookies: string, name: string): string | null {
  for (const part of cookies.split(';')) {
    const [key, ...rest] = part.trim().split('=');
    if (key === name) {
      const value = rest.join('=');
      try {
        return decodeURIComponent(value) || null;
      } catch {
        return value || null;
      }
    }
  }
  return null;
}

export function changesState(method: string): boolean {
  return !SAFE_METHODS.has(method.toUpperCase());
}

/** Adds the CSRF header to a state-changing request; reads never need it. */
export function addCsrf(request: Request, cookies: string): void {
  if (!changesState(request.method)) return;
  const token = readCookie(cookies, CSRF_COOKIE);
  if (token) request.headers.set(CSRF_HEADER, token);
}

// Email links carry a one-time token in the address (`/verify?token=...`).
// Read it once, then take it out of the address bar and history, so it
// can't leak through a screenshot, a shared link or the Referer header.

export function takeToken(): string | null {
  const url = new URL(location.href);
  const token = url.searchParams.get('token');
  if (token !== null) {
    url.searchParams.delete('token');
    history.replaceState(history.state, '', url.pathname + url.search + url.hash);
  }
  return token;
}

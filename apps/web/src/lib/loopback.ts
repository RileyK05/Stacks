// A desktop sign-in may only send its one-time code back to the app on this
// computer: plain http to a loopback host with an explicit port, no
// credentials or fragment (RFC 8252). The server enforces the same rule;
// this check lets the page refuse a crafted link before asking anything.

const LOOPBACK = new Set(['127.0.0.1', 'localhost', '[::1]']);

export function isLoopbackRedirect(raw: string): boolean {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return false;
  }
  return (
    url.protocol === 'http:' &&
    LOOPBACK.has(url.hostname) &&
    url.port !== '' &&
    url.username === '' &&
    url.password === '' &&
    url.hash === ''
  );
}

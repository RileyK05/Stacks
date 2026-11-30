// Where to go after signing in. `?next=` comes from the address bar, so
// anyone can craft it: only a path on this site is followed, never another
// origin (`//evil.example`, `/\evil.example`, `https://...`).

export function safeNext(raw: string | null | undefined, fallback = '/'): string {
  if (!raw) return fallback;
  if (!raw.startsWith('/') || raw.startsWith('//') || raw.startsWith('/\\')) return fallback;
  if (/[\u0000-\u001f]/.test(raw)) return fallback;
  try {
    const url = new URL(raw, 'https://stacks.invalid');
    if (url.origin !== 'https://stacks.invalid') return fallback;
    return url.pathname + url.search + url.hash;
  } catch {
    return fallback;
  }
}

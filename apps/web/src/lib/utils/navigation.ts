// How a page keeps its place (tab, chat, search text) across reloads and
// Back/Forward.
//
// SvelteKit's `replaceState` is shallow: the address bar changes, but the
// history entry keeps the URL the page was navigated to, and Back to that
// entry navigates to that URL and restores only `page.state`. So a page
// writes its place both to the address (for reloads and links) and to
// `page.state` (for Back), and starts from `page.state` first.

/** Where a navigation went, as SvelteKit's `afterNavigate` reports it. */
export interface NavigationLike {
  type: string;
  from: { url: URL } | null;
  to: { url: URL } | null;
}

/**
 * A navigation that stays on the same page but should show another place
 * in it: a link or palette hit to another tab, chat or passage of the open
 * page (only the query differs), or Back/Forward between two entries of
 * that page (their restored place lives in `page.state`, which the URL
 * alone doesn't show). SvelteKit keeps the page component for these, and
 * pages read their place once when they start, so the app layout re-creates
 * the page. A page's own `replaceState` is not a navigation and never gets
 * here.
 */
export function reopensPage(navigation: NavigationLike): boolean {
  if (navigation.type === 'enter' || !navigation.from || !navigation.to) return false;
  const from = navigation.from.url;
  const to = navigation.to.url;
  if (from.pathname !== to.pathname) return false;
  return navigation.type === 'popstate' || from.search !== to.search;
}

/** A place a page keeps in `page.state`; null means "none" (no open chat). */
export type Place = Record<string, string | null | undefined>;

/** Where a page should start: what Back restored, else the address. */
export function placeParam(name: string, url: URL, state: object): string | null {
  const saved = (state as Place)[name];
  if (saved !== undefined) return saved;
  return url.searchParams.get(name);
}

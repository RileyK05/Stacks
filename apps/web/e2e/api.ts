import type { Page, Route } from '@playwright/test';
import fixtures from './fixtures.json' with { type: 'json' };

// The web API as one signed-in account sees it, from responses recorded
// against a local server (one course, two chats, two assistant threads, one
// source with two passages). Anything not listed answers 404, so a page that
// starts calling something new fails loudly here.

export const ids = {
  course: fixtures.ids.course,
  source: fixtures.ids.source,
  chunks: fixtures.ids.chunks as [string, string],
  chats: fixtures.conversations.map((c) => c.conversation_id) as [string, string],
  chatTitles: fixtures.conversations.map((c) => c.title) as [string, string],
  threads: fixtures.threads.map((t) => t.thread_id) as [string, string],
  threadTitles: fixtures.threads.map((t) => t.title) as [string, string]
};

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

export async function mockApi(page: Page): Promise<void> {
  await page.context().addCookies([
    { name: 'stacks_csrf', value: 'test-csrf', domain: '127.0.0.1', path: '/' }
  ]);
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace(/^\/api/, '');
    const method = route.request().method();
    const C = `/courses/${ids.course}`;
    const S = `${C}/sources/${ids.source}`;
    if (method !== 'GET') return json(route, { detail: 'read-only test' }, 405);
    if (path === '/auth/me') return json(route, fixtures.me);
    if (path === C) return json(route, fixtures.course);
    if (path === `${C}/sources`) return json(route, fixtures.sources);
    if (path === `${C}/conversations`) return json(route, fixtures.conversations);
    const chat = path.match(new RegExp(`^${C}/conversations/([^/]+)$`));
    if (chat) {
      const found = (fixtures.conversation as Record<string, unknown>)[chat[1]];
      return found ? json(route, found) : json(route, { detail: 'not found' }, 404);
    }
    if (path.startsWith(`${C}/traces/`)) return json(route, []);
    if (path === `${C}/retrieval-settings`) return json(route, fixtures.retrieval);
    if (path === `${C}/artifacts`) return json(route, fixtures.artifacts);
    if (path === `${C}/learning`) return json(route, fixtures.learning);
    if (path === `${S}/outline`) return json(route, fixtures.outline);
    if (path === `${S}/content`) return route.fulfill({ status: 200, contentType: 'text/markdown', body: fixtures.content });
    const passage = path.match(new RegExp(`^${S}/chunks/([^/]+)$`));
    if (passage) return json(route, (fixtures.chunk as Record<string, unknown>)[passage[1]]);
    if (path === '/assistant/threads') return json(route, fixtures.threads);
    const thread = path.match(/^\/assistant\/threads\/([^/]+)$/);
    if (thread) return json(route, (fixtures.thread as Record<string, unknown>)[thread[1]]);
    if (path === '/assistant/notes') return json(route, fixtures.notes);
    if (path === '/assistant/capabilities') return json(route, fixtures.capabilities);
    if (path === '/assistant/place') return json(route, fixtures.place);
    if (path === '/assessments/upcoming') return json(route, fixtures.upcoming);
    if (path === '/search') {
      const q = (url.searchParams.get('q') ?? '').toLowerCase();
      return json(route, q && 'osmosis'.startsWith(q.slice(0, 7)) ? fixtures.search_osmosis : { query: q, results: [] });
    }
    return json(route, { detail: `not mocked: ${method} ${path}` }, 404);
  });
}

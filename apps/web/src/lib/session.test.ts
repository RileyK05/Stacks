import assert from 'node:assert/strict';
import { test } from 'node:test';
import { CSRF_HEADER } from './csrf';
import { createSessionFetch } from './session';

function harness(statuses: number[], renewed = true) {
  const seen: Request[] = [];
  let cookies = 'stacks_csrf=old';
  let refreshes = 0;
  let expired = 0;
  const sessionFetch = createSessionFetch({
    async fetch(request) {
      seen.push(request);
      const status = statuses.shift() ?? 200;
      return new Response('{}', { status });
    },
    async refresh() {
      refreshes += 1;
      await new Promise((resolve) => setTimeout(resolve, 5));
      cookies = 'stacks_csrf=new';
      return renewed;
    },
    cookies: () => cookies,
    onExpired: () => {
      expired += 1;
    }
  });
  return { sessionFetch, seen, counts: () => ({ refreshes, expired }) };
}

test('an expired session is renewed and the request retried with the new CSRF token', async () => {
  const h = harness([401, 200]);
  const body = JSON.stringify({ name: 'Biology' });
  const request = new Request('https://stacks.test/api/courses', {
    method: 'POST',
    headers: { [CSRF_HEADER]: 'old', 'content-type': 'application/json' },
    body
  });
  const response = await h.sessionFetch(request);
  assert.equal(response.status, 200);
  assert.equal(h.seen.length, 2);
  assert.equal(h.seen[1].headers.get(CSRF_HEADER), 'new');
  assert.equal(await h.seen[1].text(), body);
  assert.deepEqual(h.counts(), { refreshes: 1, expired: 0 });
});

test('requests failing together share one renewal', async () => {
  const h = harness([401, 401, 401, 200, 200, 200]);
  const responses = await Promise.all(
    ['a', 'b', 'c'].map((name) => h.sessionFetch(new Request(`https://stacks.test/api/${name}`)))
  );
  assert.deepEqual(
    responses.map((r) => r.status),
    [200, 200, 200]
  );
  assert.equal(h.counts().refreshes, 1);
});

test('a session that cannot be renewed ends: the 401 stands and the app is told', async () => {
  const h = harness([401], false);
  const response = await h.sessionFetch(new Request('https://stacks.test/api/courses'));
  assert.equal(response.status, 401);
  assert.deepEqual(h.counts(), { refreshes: 1, expired: 1 });
});

test('a wrong password is not an expired session', async () => {
  const h = harness([401]);
  const response = await h.sessionFetch(
    new Request('https://stacks.test/api/auth/login', { method: 'POST', body: '{}' })
  );
  assert.equal(response.status, 401);
  assert.deepEqual(h.counts(), { refreshes: 0, expired: 0 });
});

test('other refusals pass straight through', async () => {
  for (const status of [402, 403, 413, 429]) {
    const h = harness([status]);
    const response = await h.sessionFetch(new Request('https://stacks.test/api/courses'));
    assert.equal(response.status, status);
    assert.equal(h.counts().refreshes, 0);
  }
});

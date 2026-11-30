import assert from 'node:assert/strict';
import { test } from 'node:test';
import { CSRF_HEADER, addCsrf, readCookie } from './csrf';

const cookies = 'theme=dark; stacks_csrf=abc%2D123; other=x=y';

test('reads one cookie out of the page cookies', () => {
  assert.equal(readCookie(cookies, 'stacks_csrf'), 'abc-123');
  assert.equal(readCookie(cookies, 'other'), 'x=y');
  assert.equal(readCookie(cookies, 'missing'), null);
  assert.equal(readCookie('', 'stacks_csrf'), null);
});

test('state-changing requests echo the CSRF cookie in the header', () => {
  for (const method of ['POST', 'PUT', 'PATCH', 'DELETE']) {
    const request = new Request('https://stacks.test/api/courses', { method });
    addCsrf(request, cookies);
    assert.equal(request.headers.get(CSRF_HEADER), 'abc-123', method);
  }
});

test('reads never carry the token', () => {
  for (const method of ['GET', 'HEAD', 'OPTIONS']) {
    const request = new Request('https://stacks.test/api/courses', { method });
    addCsrf(request, cookies);
    assert.equal(request.headers.get(CSRF_HEADER), null, method);
  }
});

test('no cookie, no header: the server answers 403 instead of guessing', () => {
  const request = new Request('https://stacks.test/api/courses', { method: 'POST' });
  addCsrf(request, 'theme=dark');
  assert.equal(request.headers.get(CSRF_HEADER), null);
});

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { placeParam, reopensPage } from './navigation';

const at = (path: string) => ({ url: new URL(path, 'http://localhost') });
const nav = (type: string, from: string | null, to: string | null) => ({
  type,
  from: from === null ? null : at(from),
  to: to === null ? null : at(to)
});

test('another tab, chat or passage of the open page re-opens it', () => {
  assert.equal(reopensPage(nav('goto', '/courses/c1', '/courses/c1?tab=sources')), true);
  assert.equal(reopensPage(nav('link', '/courses/c1?chat=a', '/courses/c1?chat=b')), true);
  assert.equal(reopensPage(nav('link', '/courses/c1/sources/s1?chunk=p1', '/courses/c1/sources/s1?chunk=p2')), true);
  assert.equal(reopensPage(nav('goto', '/assistant', '/assistant?chat=t1')), true);
});

test('Back or Forward within a page always re-opens it, even to the same URL', () => {
  // The two entries can share a URL and differ only in their saved place.
  assert.equal(reopensPage(nav('popstate', '/courses/c1', '/courses/c1')), true);
  assert.equal(reopensPage(nav('popstate', '/courses/c1?chat=b', '/courses/c1')), true);
});

test('a new page, the same address, or the first load does not', () => {
  assert.equal(reopensPage(nav('link', '/', '/courses/c1?tab=sources')), false);
  assert.equal(reopensPage(nav('popstate', '/today', '/courses/c1')), false);
  assert.equal(reopensPage(nav('link', '/courses/c1?tab=sources', '/courses/c1?tab=sources')), false);
  assert.equal(reopensPage(nav('enter', null, '/assistant?chat=t1')), false);
  assert.equal(reopensPage(nav('link', '/courses/c1', '/courses/c1#top')), false);
});

test('a page starts from what Back restored, then from its address', () => {
  const url = new URL('http://localhost/courses/c1?chat=b');
  assert.equal(placeParam('tab', url, { tab: 'sources', chat: 'a' }), 'sources');
  assert.equal(placeParam('chat', url, { tab: 'sources', chat: 'a' }), 'a');
  assert.equal(placeParam('chat', url, { chat: null }), null, 'a saved "no chat" wins over the address');
  assert.equal(placeParam('chat', url, {}), 'b');
  assert.equal(placeParam('tab', url, {}), null);
});

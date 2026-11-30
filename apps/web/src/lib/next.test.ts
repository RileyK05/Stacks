import assert from 'node:assert/strict';
import { test } from 'node:test';
import { safeNext } from './next';

test('paths on this site are followed', () => {
  assert.equal(safeNext('/courses/abc?tab=chat#x'), '/courses/abc?tab=chat#x');
  assert.equal(safeNext('/account'), '/account');
});

test('anything that leaves the site falls back', () => {
  for (const raw of [
    'https://evil.example',
    '//evil.example/path',
    '/\\evil.example',
    'javascript:alert(1)',
    'courses',
    '/\u0000evil',
    '',
    null,
    undefined
  ]) {
    assert.equal(safeNext(raw), '/', String(raw));
  }
});

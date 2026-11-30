import assert from 'node:assert/strict';
import { test } from 'node:test';
import { isLoopbackRedirect } from './loopback';

test('the app on this computer is a valid destination', () => {
  assert.equal(isLoopbackRedirect('http://127.0.0.1:47000/auth/callback'), true);
  assert.equal(isLoopbackRedirect('http://localhost:5000/auth/callback'), true);
  assert.equal(isLoopbackRedirect('http://[::1]:5000/auth/callback'), true);
});

test('anything else is refused', () => {
  for (const raw of [
    'https://127.0.0.1:47000/cb',
    'http://evil.example:80/cb',
    'http://127.0.0.1.evil.example:80/cb',
    'http://127.0.0.1/cb',
    'http://user:pw@127.0.0.1:5000/cb',
    'http://127.0.0.1:5000/cb#frag',
    'javascript:alert(1)',
    ''
  ]) {
    assert.equal(isLoopbackRedirect(raw), false, raw);
  }
});

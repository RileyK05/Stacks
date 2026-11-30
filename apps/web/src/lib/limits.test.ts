import assert from 'node:assert/strict';
import { test } from 'node:test';
import { describeLimit, share } from './limits';

// The server's own wording (src/backend/editions/web/metering.py).
const UNVERIFIED = 'confirm your email to use Stacks credits (or add your own key)';
const USED_UP =
  "this week's Stacks credits are used up; they renew on Monday (your own key and local models still work)";
const PAUSED =
  'Stacks credits are paused for everyone right now; your own key and local models still work';
const STORAGE = 'this course is at its cloud storage limit';

test('an unverified account is told to confirm its email', () => {
  assert.equal(describeLimit({ status: 402, message: UNVERIFIED })?.kind, 'unverified');
});

test('over budget says when credits renew and that own keys still work', () => {
  const limit = describeLimit({ status: 402, message: USED_UP });
  assert.equal(limit?.kind, 'over_budget');
  assert.match(limit!.message, /Monday/);
  assert.match(limit!.message, /own key/);
  assert.equal(limit?.action?.href, '/account');
});

test('the tripped breaker is not blamed on the account', () => {
  const limit = describeLimit({ status: 402, message: PAUSED });
  assert.equal(limit?.kind, 'paused');
  assert.match(limit!.message, /everyone/);
});

test('over storage keeps the reason the server gave', () => {
  const limit = describeLimit({ status: 413, message: STORAGE });
  assert.equal(limit?.kind, 'over_storage');
  assert.equal(limit?.message, STORAGE);
});

test('rate limits ask to wait', () => {
  assert.equal(describeLimit({ status: 429, message: '' })?.kind, 'rate_limited');
});

test('no model on the server points to an own key', () => {
  const limit = describeLimit({ status: 503, message: 'no model provider configured — choose one in Settings' });
  assert.equal(limit?.kind, 'no_model');
  assert.equal(limit?.action?.href, '/account');
});

test('anything else is not a limit', () => {
  for (const status of [400, 401, 403, 404, 422, 500, 503]) {
    assert.equal(describeLimit({ status, message: 'x' }), null, String(status));
  }
});

test('meters clamp to the bar', () => {
  assert.equal(share(50, 100), 0.5);
  assert.equal(share(150, 100), 1);
  assert.equal(share(0, 0), 1);
  assert.equal(share(-5, 100), 0);
});

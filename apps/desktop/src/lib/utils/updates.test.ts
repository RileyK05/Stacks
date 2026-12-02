import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  AUTO_CHECK_INTERVAL_MS,
  notesSummary,
  parseTimestamp,
  percent,
  shouldAutoCheck
} from './updates';

const NOW = 1_800_000_000_000;

test('a launch checks when never checked, and again once the interval has passed', () => {
  assert.equal(shouldAutoCheck(true, null, NOW), true);
  assert.equal(shouldAutoCheck(true, NOW - 1000, NOW), false);
  assert.equal(shouldAutoCheck(true, NOW - AUTO_CHECK_INTERVAL_MS, NOW), true);
});

test('turning automatic checks off stops them', () => {
  assert.equal(shouldAutoCheck(false, null, NOW), false);
});

test('a last check in the future (clock moved back) counts as due', () => {
  assert.equal(shouldAutoCheck(true, NOW + 60_000, NOW), true);
});

test('progress is a whole percentage, unknown until the size is known', () => {
  assert.equal(percent(0, null), null);
  assert.equal(percent(5, 0), null);
  assert.equal(percent(50, 200), 25);
  assert.equal(percent(199, 200), 99);
  assert.equal(percent(300, 200), 100);
});

test('unreadable stored timestamps count as never checked', () => {
  assert.equal(parseTimestamp(null), null);
  assert.equal(parseTimestamp(''), null);
  assert.equal(parseTimestamp('soon'), null);
  assert.equal(parseTimestamp('-5'), null);
  assert.equal(parseTimestamp(String(NOW)), NOW);
});

test('the notes summary is the first real paragraph, shortened', () => {
  assert.equal(notesSummary(null), '');
  assert.equal(notesSummary('### Added\n\n- Flashcards sync\n- Faster search'), 'Flashcards sync Faster search');
  const long = notesSummary('x'.repeat(400), 20);
  assert.equal(long.length, 20);
  assert.ok(long.endsWith('…'));
});

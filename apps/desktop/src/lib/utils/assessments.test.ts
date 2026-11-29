import assert from 'node:assert/strict';
import { test } from 'node:test';
import { daysUntil, formatDue, localToday, parsePercent, relativeDue, standingText } from './assessments';

test('due dates format with the weekday and a 12-hour time', () => {
  assert.equal(formatDue('2026-09-30'), 'Wed, Sep 30');
  assert.equal(formatDue('2026-12-14', '11:30'), 'Mon, Dec 14 · 11:30 AM');
  assert.equal(formatDue('2026-12-14', '17:05'), 'Mon, Dec 14 · 5:05 PM');
  assert.equal(formatDue('2026-12-14', '00:00'), 'Mon, Dec 14 · 12:00 AM');
  assert.equal(formatDue(null), 'No date');
});

test('relative due dates count calendar days', () => {
  assert.equal(daysUntil('2026-03-09', '2026-03-07'), 2);
  assert.equal(relativeDue('2026-11-14', '2026-11-14'), 'today');
  assert.equal(relativeDue('2026-11-15', '2026-11-14'), 'tomorrow');
  assert.equal(relativeDue('2026-11-04', '2026-11-14'), '10 days ago');
  assert.equal(relativeDue('2027-01-01', '2026-12-31'), 'tomorrow');
  assert.equal(localToday(new Date(2026, 0, 5, 23, 30)), '2026-01-05');
});

test('percentages parse, clear and reject', () => {
  assert.equal(parsePercent('20'), 20);
  assert.equal(parsePercent(' 92.5% '), 92.5);
  assert.equal(parsePercent(''), null);
  assert.equal(parsePercent('101'), undefined);
  assert.equal(parsePercent('105', 200), 105);
  assert.equal(parsePercent('A-'), undefined);
  assert.equal(parsePercent('-5'), undefined);
});

test('the standing line says what is graded and what is left', () => {
  assert.equal(
    standingText({ total_weight: 100, graded_weight: 40, earned: 32, current_percent: 80 }),
    '80% so far, over 40% of the course · 60% still to come'
  );
  assert.equal(
    standingText({ total_weight: 85, graded_weight: 0, earned: 0, current_percent: null }),
    'No grades entered yet · weights add up to 85%'
  );
  assert.equal(standingText({ total_weight: 0, graded_weight: 0, earned: 0, current_percent: null }), '');
});

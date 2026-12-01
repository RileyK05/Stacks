import assert from 'node:assert/strict';
import { test } from 'node:test';
import { agenda, agendaKey } from './agenda';

// 2026-12-02 is a Wednesday.
const WEDNESDAY = '2026-12-02';

test('a due date lands in the bucket a student would name', () => {
  assert.equal(agendaKey('2026-12-02', WEDNESDAY), 'today');
  assert.equal(agendaKey('2026-12-03', WEDNESDAY), 'tomorrow');
  assert.equal(agendaKey('2026-12-04', WEDNESDAY), 'this_week');
  assert.equal(agendaKey('2026-12-06', WEDNESDAY), 'this_week'); // Sunday ends the week
  assert.equal(agendaKey('2026-12-07', WEDNESDAY), 'next_week'); // Monday starts the next
  assert.equal(agendaKey('2026-12-13', WEDNESDAY), 'next_week');
  assert.equal(agendaKey('2026-12-14', WEDNESDAY), 'later');
});

test('on a Sunday, Monday is tomorrow and the rest is next week', () => {
  assert.equal(agendaKey('2026-12-07', '2026-12-06'), 'tomorrow');
  assert.equal(agendaKey('2026-12-08', '2026-12-06'), 'next_week');
  assert.equal(agendaKey('2026-12-13', '2026-12-06'), 'next_week');
  assert.equal(agendaKey('2026-12-14', '2026-12-06'), 'later');
});

test('groups come in calendar order, timed work before undated-time work that day', () => {
  const groups = agenda(
    [
      { id: 'later', due_date: '2026-12-20', due_time: null },
      { id: 'no-time', due_date: '2026-12-02', due_time: null },
      { id: 'morning', due_date: '2026-12-02', due_time: '09:00' },
      { id: 'undated', due_date: null, due_time: null },
      { id: 'friday', due_date: '2026-12-04', due_time: null }
    ],
    WEDNESDAY
  );
  assert.deepEqual(groups.map((group) => group.key), ['today', 'this_week', 'later']);
  assert.deepEqual(groups[0].items.map((item) => item.id), ['morning', 'no-time']);
  assert.equal(groups.flatMap((group) => group.items).some((item) => item.id === 'undated'), false);
});

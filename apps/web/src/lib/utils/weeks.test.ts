import assert from 'node:assert/strict';
import { test } from 'node:test';
import { formatWeeks, parseWeeks, sameWeeks, weekOriginLabel } from './weeks';

test('weeks parse from lists, ranges and blanks', () => {
  assert.deepEqual(parseWeeks('3'), [3]);
  assert.deepEqual(parseWeeks(' 7, 6 ,7 '), [6, 7]);
  assert.deepEqual(parseWeeks('6-7'), [6, 7]);
  assert.deepEqual(parseWeeks('6 - 8, 2'), [2, 6, 7, 8]);
  assert.deepEqual(parseWeeks('9–7'), [7, 8, 9]);
  assert.deepEqual(parseWeeks('4 5; 1'), [1, 4, 5]);
  assert.deepEqual(parseWeeks(''), []);
  assert.deepEqual(parseWeeks('   '), []);
});

test('weeks outside the course or that are not numbers are rejected', () => {
  assert.equal(parseWeeks('0'), null);
  assert.equal(parseWeeks('53'), null);
  assert.equal(parseWeeks('50-53'), null);
  assert.equal(parseWeeks('week 3'), null);
  assert.equal(parseWeeks('3.5'), null);
  assert.equal(parseWeeks('1-'), null);
});

test('weeks format, compare and name their origin', () => {
  assert.equal(formatWeeks([6, 7]), '6, 7');
  assert.equal(formatWeeks([]), '');
  assert.ok(sameWeeks([6, 7], [6, 7]));
  assert.ok(!sameWeeks([6], [6, 7]));
  assert.equal(weekOriginLabel('syllabus'), 'from the syllabus');
  assert.equal(weekOriginLabel(null), 'no week');
});

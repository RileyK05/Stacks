import assert from 'node:assert/strict';
import { test } from 'node:test';
import { canvasOrigin, isSyncing, jobText, syncSummary } from './canvas';

test('a pasted Canvas address becomes its https origin', () => {
  assert.equal(canvasOrigin('canvas.example.edu'), 'https://canvas.example.edu');
  assert.equal(canvasOrigin(' https://Canvas.Example.edu/courses/101/modules '), 'https://canvas.example.edu');
  assert.equal(canvasOrigin('http://localhost:3000/x'), 'http://localhost:3000');
  assert.equal(canvasOrigin('http://canvas.example.edu'), null);
  assert.equal(canvasOrigin('not a host'), null);
  assert.equal(canvasOrigin('intranet'), null);
  assert.equal(canvasOrigin(''), null);
});

test('a sync summary names what changed and what was left out', () => {
  assert.equal(
    syncSummary({ added: 4, updated: 0, assignments: 6, skipped: [{ name: 'map.png', reason: 'type' }] }),
    '4 new files · 6 assignments · 1 skipped'
  );
  assert.equal(syncSummary({ added: 1, updated: 2, assignments: 1 }), '1 new file · 2 updated · 1 assignment');
  assert.equal(syncSummary({ added: 0, updated: 0, unchanged: 9 }), 'No new files');
  assert.equal(syncSummary({ error: 'Canvas returned 500' }), 'Last sync failed: Canvas returned 500');
  assert.equal(syncSummary(null), '');
});

test('a running sync says where it is', () => {
  assert.equal(jobText({ state: 'running', phase: 'Downloading files', done: 2, total: 12 }), 'Downloading files 3 of 12');
  assert.equal(jobText({ state: 'running', phase: 'Downloading files', done: 12, total: 12 }), 'Downloading files 12 of 12');
  assert.equal(jobText({ state: 'running', phase: 'Reading assignments', done: 0, total: 0 }), 'Reading assignments');
  assert.equal(jobText({ state: 'queued', phase: '', done: 0, total: 0 }), 'Waiting for another sync');
  assert.equal(jobText({ state: 'done', phase: '', done: 0, total: 0 }), '');
  assert.ok(isSyncing({ state: 'queued', phase: '', done: 0, total: 0 }));
  assert.ok(!isSyncing({ state: 'failed', phase: '', done: 0, total: 0 }));
});

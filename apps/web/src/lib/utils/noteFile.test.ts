import assert from 'node:assert/strict';
import { test } from 'node:test';
import { NOTE_MAX_CHARS, noteFile, noteFilename, noteProblem } from './noteFile';

test('a title becomes a safe Markdown filename', () => {
  assert.equal(noteFilename('Lecture 4: The Cell Membrane'), 'Lecture 4 The Cell Membrane.md');
  assert.equal(noteFilename('../../etc/passwd'), 'etc passwd.md');
  assert.equal(noteFilename('  '), 'Note.md');
  assert.equal(noteFilename('.hidden'), 'hidden.md');
  assert.equal(noteFilename('a'.repeat(300)).length, 83);
  assert.equal(noteFilename('What is "osmosis"?'), 'What is osmosis.md');
});

test('an empty or oversized note is refused with a reason', () => {
  assert.equal(noteProblem({ title: 'x', text: '   ' }), 'Write or paste the note first.');
  assert.match(noteProblem({ title: '', text: 'a'.repeat(NOTE_MAX_CHARS + 1) }) ?? '', /too long/);
  assert.equal(noteProblem({ title: '', text: 'Osmosis moves water.' }), null);
});

test('the file carries the title as a heading unless the text already has one', async () => {
  const titled = noteFile({ title: 'Osmosis', text: 'Water crosses the membrane.' });
  assert.equal(titled.name, 'Osmosis.md');
  assert.equal(titled.type, 'text/markdown');
  assert.equal(await titled.text(), '# Osmosis\n\nWater crosses the membrane.\n');

  const headed = noteFile({ title: 'Osmosis', text: '# My heading\n\nBody' });
  assert.equal(await headed.text(), '# My heading\n\nBody\n');

  const untitled = noteFile({ title: '', text: 'Just text' });
  assert.equal(untitled.name, 'Note.md');
  assert.equal(await untitled.text(), 'Just text\n');
});

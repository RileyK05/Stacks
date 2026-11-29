import assert from 'node:assert/strict';
import { test } from 'node:test';
import { clock, parseTranscript } from './transcript';

test('VTT cues keep their start time and strip markup', () => {
  const cues = parseTranscript(`WEBVTT

00:00:01.000 --> 00:00:04.500
<v Instructor>Linear maps preserve addition</v>

00:01:20.000 --> 00:01:25.000
A basis is a spanning set.
`);
  assert.deepEqual(
    cues.map((cue) => [cue.label, cue.text]),
    [
      ['0:01', 'Linear maps preserve addition'],
      ['1:20', 'A basis is a spanning set.']
    ]
  );
});

test('SRT cue ids and comma timestamps parse the same way', () => {
  const cues = parseTranscript(
    '1\n00:00:02,000 --> 00:00:05,000\nFirst point.\n\n2\n00:00:06,000 --> 00:00:09,000\nSecond &amp; final.\n'
  );
  assert.equal(cues.length, 2);
  assert.equal(cues[0].label, '0:02');
  assert.equal(cues[1].text, 'Second &amp; final.');
});

test('clock handles an hour boundary', () => {
  assert.equal(clock(65), '1:05');
  assert.equal(clock(3661), '1:01:01');
});

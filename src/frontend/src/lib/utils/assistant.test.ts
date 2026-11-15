import assert from 'node:assert/strict';
import { test } from 'node:test';
import { compact, stepLine, toolIcon, toolName, usageLine } from './assistant';

test('steps read as what was done and what came back', () => {
  assert.equal(
    stepLine({ tool: 'search', arg: 'paging', summary: '4 passages from 2 courses' }),
    'Search “paging” · 4 passages from 2 courses'
  );
  assert.equal(stepLine({ tool: 'due', arg: '14', summary: '2 due in the next 14 days' }), 'Deadlines · 2 due in the next 14 days');
  const long = 'a'.repeat(80);
  assert.match(stepLine({ tool: 'tutor', arg: long, summary: 'Asked' }), /a…” · Asked$/);
  assert.equal(toolName('mystery'), 'mystery');
  assert.equal(toolIcon('mystery'), 'sparkles');
});

test('the cost of a reply is shown in calls and tokens', () => {
  assert.equal(usageLine({ model_calls: 1, input_tokens: 900, output_tokens: 80 }), '1 model call · 980 tokens');
  assert.equal(usageLine({ model_calls: 3, input_tokens: 4100, output_tokens: 300 }), '3 model calls · 4.4k tokens');
  assert.equal(usageLine({ model_calls: 2, input_tokens: 0, output_tokens: 0 }), '2 model calls');
  assert.equal(usageLine(null), '');
  assert.equal(compact(12_345), '12k');
});

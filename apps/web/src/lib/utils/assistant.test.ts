import assert from 'node:assert/strict';
import { test } from 'node:test';
import { compact, pageContext, stepLine, toolIcon, toolName, usageLine } from './assistant';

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

test('the page a message is sent from is read off the route', () => {
  const none = new URLSearchParams();
  const source = pageContext(
    '/(app)/courses/[id]/sources/[sourceId]',
    { id: 'c', sourceId: 's' },
    new URLSearchParams('chunk=p'),
    '  picked text  '
  );
  assert.deepEqual(source, { course_id: 'c', source_id: 's', chunk_id: 'p', selection: 'picked text' });
  // A passage only counts on its own source's page.
  assert.deepEqual(pageContext('/(app)/courses/[id]', { id: 'c' }, new URLSearchParams('chunk=p&tab=sources')), {
    course_id: 'c',
    view: 'sources'
  });
  assert.equal(pageContext('/(app)/courses/[id]', { id: 'c' }, new URLSearchParams('tab=bogus')).view, 'chat');
  assert.equal(pageContext('/(app)/courses/[id]/progress', { id: 'c' }, none).view, 'progress');
  assert.deepEqual(pageContext('/(app)/account', {}, none), { view: 'account' });
  assert.deepEqual(pageContext('/(app)/today', {}, none), { view: 'today' });
  // Desktop-only course tabs don't exist on web; an old link falls back to chat.
  assert.equal(pageContext('/(app)/courses/[id]', { id: 'c' }, new URLSearchParams('tab=browser')).view, 'chat');
  assert.deepEqual(pageContext('/(app)/assistant', {}, none), {});
  assert.equal(pageContext(null, {}, none, 'x'.repeat(5000)).selection?.length, 4000);
});

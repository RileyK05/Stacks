import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  describeBrowserMode,
  filterInteractiveElements,
  formatBrowserInputToUrl
} from './browser';

test('formatBrowserInputToUrl normalizes URLs, search queries, and rejects unsafe schemes', () => {
  assert.equal(formatBrowserInputToUrl(''), '');
  assert.equal(formatBrowserInputToUrl('   '), '');
  assert.equal(
    formatBrowserInputToUrl('en.wikipedia.org/wiki/Mitosis'),
    'https://en.wikipedia.org/wiki/Mitosis'
  );
  assert.equal(
    formatBrowserInputToUrl('https://arxiv.org/abs/2401.00001'),
    'https://arxiv.org/abs/2401.00001'
  );
  assert.equal(
    formatBrowserInputToUrl('cellular respiration ATP yield'),
    'https://html.duckduckgo.com/html/?q=cellular%20respiration%20ATP%20yield'
  );
  assert.equal(formatBrowserInputToUrl('file:///etc/passwd'), '');
  assert.equal(formatBrowserInputToUrl('javascript:alert(1)'), '');
});

test('describeBrowserMode maps collaboration states to status labels and tones', () => {
  assert.deepEqual(describeBrowserMode('watching'), {
    label: 'You are browsing',
    tone: 'neutral',
    dot: false
  });
  assert.deepEqual(describeBrowserMode('driving'), {
    label: 'Stacks is driving',
    tone: 'accent',
    dot: true
  });
  assert.deepEqual(describeBrowserMode('handed_off'), {
    label: 'Paused — You have control',
    tone: 'warning',
    dot: true
  });
  assert.deepEqual(describeBrowserMode('done'), {
    label: 'Goal complete',
    tone: 'success',
    dot: false
  });
  assert.deepEqual(describeBrowserMode('refused'), {
    label: 'Academic integrity guardrail',
    tone: 'danger',
    dot: false
  });
});

test('filterInteractiveElements filters by id, label, tag, and href', () => {
  const elements = [
    { id: 1, tag: 'a', label: 'Introduction', href: 'https://example.edu/intro' },
    { id: 2, tag: 'button', label: 'Expand proof', href: null },
    { id: 3, tag: 'input', label: 'Search articles', href: null }
  ];
  assert.equal(filterInteractiveElements(elements, '').length, 3);
  assert.deepEqual(
    filterInteractiveElements(elements, 'proof').map((e) => e.id),
    [2]
  );
  assert.deepEqual(
    filterInteractiveElements(elements, '1').map((e) => e.id),
    [1]
  );
  assert.deepEqual(
    filterInteractiveElements(elements, 'input').map((e) => e.id),
    [3]
  );
});

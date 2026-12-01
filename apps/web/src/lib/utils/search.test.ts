import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  highlightParts,
  SEARCH_KINDS,
  SEARCH_KIND_ICONS,
  SEARCH_KIND_LABELS,
  SEARCH_KIND_PLURALS,
  searchHref,
  type SearchHit
} from './search';

function hit(overrides: Partial<SearchHit> & Pick<SearchHit, 'kind' | 'target_id'>): SearchHit {
  return { title: 'A result', ...overrides };
}

test('each search kind has a label, plural, icon and unique place', () => {
  assert.equal(new Set(SEARCH_KINDS).size, SEARCH_KINDS.length);
  for (const kind of SEARCH_KINDS) {
    assert.ok(SEARCH_KIND_LABELS[kind]);
    assert.ok(SEARCH_KIND_PLURALS[kind]);
    assert.ok(SEARCH_KIND_ICONS[kind]);
  }
});

test('search hits open the exact thing they name', () => {
  assert.equal(searchHref(hit({ kind: 'course', target_id: 'c1' })), '/courses/c1');
  assert.equal(
    searchHref(hit({ kind: 'source', target_id: 's1', course_id: 'c1' })),
    '/courses/c1/sources/s1'
  );
  assert.equal(
    searchHref(
      hit({ kind: 'passage', target_id: 'chunk1', course_id: 'c1', source_id: 's1' })
    ),
    '/courses/c1/sources/s1?chunk=chunk1'
  );
  assert.equal(
    searchHref(hit({ kind: 'chat', target_id: 'chat1', course_id: 'c1' })),
    '/courses/c1?chat=chat1'
  );
  assert.equal(
    searchHref(hit({ kind: 'artifact', target_id: 'a1', course_id: 'c1' })),
    '/courses/c1/artifacts/a1'
  );
  assert.equal(
    searchHref(hit({ kind: 'assessment', target_id: 'x1', course_id: 'c1' })),
    '/courses/c1?tab=assessments'
  );
  assert.equal(searchHref(hit({ kind: 'assistant', target_id: 't1' })), '/assistant?chat=t1');
  assert.equal(searchHref(hit({ kind: 'note', target_id: 'n1' })), '/assistant');
});

test('highlighting marks every case-insensitive match without changing the text', () => {
  const parts = highlightParts('Cell energy: cell respiration', 'CELL');
  assert.deepEqual(
    parts.map((part) => [part.text, part.match]),
    [
      ['Cell', true],
      [' energy: ', false],
      ['cell', true],
      [' respiration', false]
    ]
  );
  assert.equal(parts.map((part) => part.text).join(''), 'Cell energy: cell respiration');
  assert.deepEqual(highlightParts('No needle', ''), [{ text: 'No needle', match: false }]);
  assert.deepEqual(highlightParts('No needle', 'xyz'), [{ text: 'No needle', match: false }]);
});

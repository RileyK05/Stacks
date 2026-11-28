import assert from 'node:assert/strict';
import { test } from 'node:test';
import { marked } from 'marked';
import { linkCitationTitles, renderMarkdown, renderRichText } from './render';

test('currency is text and real math still renders', () => {
  const money = renderMarkdown('Mexico got $15 million and Polk offered $100 million');
  assert.equal(money.includes('class="katex"'), false);
  assert.equal(money.includes('$15 million'), true);
  assert.equal(money.includes('$100 million'), true);

  const math = renderMarkdown('$x^2$');
  assert.equal(math.includes('class="katex"'), true);

  const fenced = renderMarkdown('```\nprice is $15\n```');
  assert.equal(fenced.includes('$15'), true);
  assert.equal(fenced.includes('class="katex"'), false);
});

test('a cited marker names the file and page, and code is left alone', () => {
  const linked = linkCitationTitles('See [2] and `keep [2]`.', [
    { marker: 2, filename: 'Week1.pdf', label: 'page 3' }
  ]);
  const html = renderMarkdown(linked);
  assert.equal(html.includes('title="Week1.pdf, page 3"'), true);
  assert.equal(html.includes('[2]'), true);
  assert.equal(linked.includes('`keep [2]`'), true);
});

test('a formatter error lets the reader fall back to plain text', (t) => {
  t.mock.method(marked, 'parse', () => {
    throw new RangeError('formatter fixture');
  });
  assert.equal(renderRichText('Readable text'), null);
});

test('grouped citation markers get a title per number', () => {
  const linked = linkCitationTitles('Land loss [6, 10].', [
    { marker: 6, filename: 'Gutierrez.pdf', label: 'page 4' },
    { marker: 10, filename: 'Gutierrez.pdf', label: 'page 9' }
  ]);
  const html = renderMarkdown(linked);
  assert.equal(html.includes('title="Gutierrez.pdf, page 4"'), true);
  assert.equal(html.includes('title="Gutierrez.pdf, page 9"'), true);
});

import DOMPurify from 'dompurify';

const SANITIZE_OPTIONS: Parameters<typeof DOMPurify.sanitize>[1] = {
  USE_PROFILES: { html: true, mathMl: true, svg: true },
  ADD_TAGS: ['semantics', 'annotation'],
  ADD_ATTR: ['title']
};

export function sanitizeHtml(html: string): string {
  if (!html.trim()) return '';
  return DOMPurify.sanitize(html, SANITIZE_OPTIONS);
}

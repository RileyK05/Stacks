import type { IconName } from '$lib/components/Icon.svelte';
import type { components } from '$lib/api/schema';

export type SearchHit = components['schemas']['SearchHitView'];
export type SearchKind = SearchHit['kind'];

export const SEARCH_KINDS: SearchKind[] = [
  'passage',
  'chat',
  'artifact',
  'source',
  'assessment',
  'course',
  'assistant',
  'note'
];

export const SEARCH_KIND_LABELS: Record<SearchKind, string> = {
  course: 'Course',
  source: 'File',
  passage: 'Passage in a file',
  chat: 'Chat',
  artifact: 'Study material',
  assessment: 'Assessment',
  assistant: 'Assistant chat',
  note: 'Note'
};

export const SEARCH_KIND_PLURALS: Record<SearchKind, string> = {
  course: 'Courses',
  source: 'Files',
  passage: 'Passages in files',
  chat: 'Chats',
  artifact: 'Study materials',
  assessment: 'Assessments',
  assistant: 'Assistant chats',
  note: 'Notes'
};

export const SEARCH_KIND_ICONS: Record<SearchKind, IconName> = {
  course: 'book',
  source: 'file-text',
  passage: 'scan-text',
  chat: 'message-square',
  artifact: 'package',
  assessment: 'calendar',
  assistant: 'sparkles',
  note: 'sticky-note'
};

/** Where a hit opens. Every hit knows enough to land on the exact thing. */
export function searchHref(hit: SearchHit): string {
  switch (hit.kind) {
    case 'course':
      return `/courses/${hit.target_id}`;
    case 'source':
      return hit.course_id ? `/courses/${hit.course_id}/sources/${hit.target_id}` : '/';
    case 'passage':
      return hit.course_id && hit.source_id
        ? `/courses/${hit.course_id}/sources/${hit.source_id}?chunk=${hit.target_id}`
        : '/';
    case 'chat':
      return hit.course_id ? `/courses/${hit.course_id}?chat=${hit.target_id}` : '/';
    case 'artifact':
      return hit.course_id
        ? `/courses/${hit.course_id}/artifacts/${hit.target_id}`
        : '/';
    case 'assessment':
      return hit.course_id ? `/courses/${hit.course_id}?tab=assessments` : '/';
    case 'assistant':
      return `/assistant?chat=${hit.target_id}`;
    case 'note':
      return '/assistant';
  }
}

export function hitKey(hit: SearchHit): string {
  return `${hit.kind}:${hit.target_id}`;
}

export interface HighlightPart {
  text: string;
  match: boolean;
}

/** Split text so a match can be marked without injecting HTML. */
export function highlightParts(text: string, query: string): HighlightPart[] {
  const needle = query.trim();
  if (!needle) return [{ text, match: false }];
  const haystack = text.toLowerCase();
  const lower = needle.toLowerCase();
  const parts: HighlightPart[] = [];
  let cursor = 0;
  while (cursor < text.length) {
    const found = haystack.indexOf(lower, cursor);
    if (found < 0) break;
    if (found > cursor) parts.push({ text: text.slice(cursor, found), match: false });
    parts.push({ text: text.slice(found, found + needle.length), match: true });
    cursor = found + needle.length;
  }
  if (cursor < text.length) parts.push({ text: text.slice(cursor), match: false });
  return parts.length > 0 ? parts : [{ text, match: false }];
}

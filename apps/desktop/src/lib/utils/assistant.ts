// Wording for the study assistant (GET/POST /assistant/*; backend
// src/backend/assistant). Pure, so the page stays markup and this is tested.

import type { IconName } from '$lib/components/Icon.svelte';

export type ToolKind = 'reads' | 'material' | 'writes' | 'hands_off';

export interface StepInfo {
  tool: string;
  ref?: string;
  arg?: string;
  summary: string;
  ok?: boolean;
}

export interface UsageInfo {
  model_calls: number;
  input_tokens: number;
  output_tokens: number;
  model?: string;
  fell_back_to_local?: boolean;
}

const TOOL_ICONS: Record<string, IconName> = {
  due: 'clock',
  plan: 'target',
  grades: 'trending-up',
  search: 'search',
  read: 'file-text',
  sources: 'folder-open',
  overview: 'book',
  progress: 'list-checks',
  remember: 'pin',
  forget: 'trash',
  add_due: 'plus',
  materials: 'library',
  open: 'arrow-right',
  make: 'file-pen',
  tutor: 'sparkles'
};

const TOOL_NAMES: Record<string, string> = {
  due: 'Deadlines',
  plan: 'Study plan',
  grades: 'Grades',
  search: 'Search',
  read: 'Read',
  sources: 'Course files',
  overview: 'Course overview',
  progress: 'Progress',
  remember: 'Remember',
  forget: 'Forget',
  add_due: 'Add deadline',
  materials: 'Saved materials',
  open: 'Open',
  make: 'Make',
  tutor: 'Course tutor'
};

export const KIND_TEXT: Record<ToolKind, { label: string; detail: string }> = {
  reads: { label: 'Looks up', detail: 'Reads your courses, deadlines and results. Changes nothing.' },
  material: {
    label: 'Reads material',
    detail: 'Reads your course files. After this, anything it wants to change waits for your approval in that reply.'
  },
  writes: {
    label: 'Changes',
    detail: 'Saves a note, a deadline or a material. You choose for each whether it may do it, must ask, or never does.'
  },
  hands_off: {
    label: 'Hands off',
    detail: "Asks a course's own tutor, which answers with citations and opens quizzes and guides in that course."
  }
};

export function toolIcon(tool: string): IconName {
  return TOOL_ICONS[tool] ?? 'sparkles';
}

export function toolName(tool: string): string {
  return TOOL_NAMES[tool] ?? tool;
}

/** "Searched “paging” · 4 passages from 2 courses". */
export function stepLine(step: StepInfo): string {
  const arg = step.arg?.trim();
  const shown = arg && ['search', 'tutor', 'remember', 'make'].includes(step.tool) ? ` “${clip(arg, 48)}”` : '';
  return `${toolName(step.tool)}${shown} · ${step.summary}`;
}

/** "1 model call · 1.2k tokens", the cost of a reply. */
export function usageLine(usage: UsageInfo | null | undefined): string {
  if (!usage || usage.model_calls === 0) return '';
  const total = usage.input_tokens + usage.output_tokens;
  const calls = `${usage.model_calls} model ${usage.model_calls === 1 ? 'call' : 'calls'}`;
  return total > 0 ? `${calls} · ${compact(total)} tokens` : calls;
}

export function compact(count: number): string {
  if (count < 1000) return `${count}`;
  return `${(count / 1000).toFixed(count >= 10_000 ? 0 : 1)}k`;
}

function clip(text: string, limit: number): string {
  return text.length <= limit ? text : `${text.slice(0, limit - 1).trimEnd()}…`;
}

/** Ideas for an empty chat, grouped by what they exercise. */
export const STARTERS: { text: string; icon: IconName; hint: string }[] = [
  { text: "What's due in the next two weeks?", icon: 'clock', hint: 'Deadlines from every course' },
  { text: 'Make me a study plan for this week', icon: 'target', hint: 'Weighs deadlines and weak topics' },
  { text: 'Where am I weakest, and what should I practise?', icon: 'trending-up', hint: 'From your quiz results' },
  { text: 'Which of my courses covers recursion?', icon: 'search', hint: 'Searches all your material' },
  { text: 'Quiz me on the main ideas of my first course', icon: 'list-checks', hint: "Hands off to that course's tutor" },
  { text: 'Remember that I learn best from worked examples', icon: 'pin', hint: 'Kept in your notes' }
];

/** Ideas for the side panel, where the page you are on is "this". */
export const HERE_STARTERS: { text: string; icon: IconName }[] = [
  { text: 'Explain this in simpler words', icon: 'sparkles' },
  { text: 'Make flashcards from this', icon: 'file-pen' },
  { text: "What's due next in this course?", icon: 'clock' }
];

export type Permission = 'auto' | 'ask' | 'off';

export const PERMISSION_TEXT: Record<Permission, string> = {
  auto: 'Just do it',
  ask: 'Ask me first',
  off: 'Never'
};

/** What the assistant is told about the page a message is sent from
 * (`PageContextIn` in the API). Built from the route alone, so any page
 * gets it without registering anything. */
export interface PageContext {
  course_id?: string;
  source_id?: string;
  chunk_id?: string;
  artifact_id?: string;
  view?: string;
  selection?: string;
}

const COURSE_TABS = new Set(['browser', 'artifacts', 'sources', 'assessments', 'memory', 'critic']);
const APP_VIEWS: Record<string, string> = {
  '/(app)': 'my courses',
  '/(app)/settings': 'settings',
  '/(app)/trash': 'trash'
};

export function pageContext(
  routeId: string | null,
  params: Record<string, string | undefined>,
  search: URLSearchParams,
  selection = ''
): PageContext {
  const context: PageContext = {};
  if (params.id) context.course_id = params.id;
  if (params.sourceId) context.source_id = params.sourceId;
  if (params.artifactId) context.artifact_id = params.artifactId;
  const chunk = search.get('chunk');
  if (context.source_id && chunk) context.chunk_id = chunk;
  if (routeId?.endsWith('/progress')) context.view = 'progress';
  else if (routeId === '/(app)/courses/[id]') {
    const tab = search.get('tab');
    context.view = tab && COURSE_TABS.has(tab) ? tab : 'chat';
  } else if (routeId && APP_VIEWS[routeId]) context.view = APP_VIEWS[routeId];
  const picked = selection.trim();
  if (picked) context.selection = picked.slice(0, 4000);
  return context;
}

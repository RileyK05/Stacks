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
  tutor: 'Course tutor'
};

export const KIND_TEXT: Record<ToolKind, { label: string; detail: string }> = {
  reads: { label: 'Looks up', detail: 'Reads your courses, deadlines and results. Changes nothing.' },
  material: {
    label: 'Reads material',
    detail: 'Reads your course files. After this, the assistant cannot change anything for the rest of that reply.'
  },
  writes: { label: 'Changes', detail: 'Saves a note or a deadline. Shown under the reply so you can undo it.' },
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
  const shown = arg && ['search', 'tutor', 'remember'].includes(step.tool) ? ` “${clip(arg, 48)}”` : '';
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

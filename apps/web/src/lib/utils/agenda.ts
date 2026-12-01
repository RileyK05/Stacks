import { daysUntil } from './assessments';

/** Dated work, bucketed the way a student reads a week: today, tomorrow,
 * the rest of this week, next week, later. Dates are calendar dates
 * ("YYYY-MM-DD"), so a time zone cannot move an item between buckets. */

export type AgendaKey = 'today' | 'tomorrow' | 'this_week' | 'next_week' | 'later';

export interface AgendaGroup<T> {
  key: AgendaKey;
  label: string;
  items: T[];
}

const LABELS: Record<AgendaKey, string> = {
  today: 'Today',
  tomorrow: 'Tomorrow',
  this_week: 'Later this week',
  next_week: 'Next week',
  later: 'After that'
};
const ORDER: AgendaKey[] = ['today', 'tomorrow', 'this_week', 'next_week', 'later'];

/** Days left in the week that contains `today`, Monday first (Sunday → 0). */
function daysLeftInWeek(today: string): number {
  const weekday = new Date(`${today}T00:00:00Z`).getUTCDay();
  return (7 - weekday) % 7;
}

export function agendaKey(dueDate: string, today: string): AgendaKey {
  const days = daysUntil(dueDate, today);
  if (days <= 0) return 'today';
  if (days === 1) return 'tomorrow';
  const left = daysLeftInWeek(today);
  if (days <= left) return 'this_week';
  if (days <= left + 7) return 'next_week';
  return 'later';
}

export function agenda<T extends { due_date: string | null; due_time?: string | null }>(
  items: T[],
  today: string
): AgendaGroup<T>[] {
  const buckets = new Map<AgendaKey, T[]>();
  const dated = items
    .filter((item): item is T & { due_date: string } => item.due_date !== null)
    .sort((a, b) => `${a.due_date}T${a.due_time ?? '99'}`.localeCompare(`${b.due_date}T${b.due_time ?? '99'}`));
  for (const item of dated) {
    const key = agendaKey(item.due_date, today);
    buckets.set(key, [...(buckets.get(key) ?? []), item]);
  }
  return ORDER.filter((key) => buckets.has(key)).map((key) => ({ key, label: LABELS[key], items: buckets.get(key)! }));
}

/** Assessments as the course's Assessments tab shows and edits them. */

export type AssessmentKind =
  | 'exam'
  | 'quiz'
  | 'paper'
  | 'project'
  | 'presentation'
  | 'assignment'
  | 'participation'
  | 'other';

export const KIND_LABELS: Record<AssessmentKind, string> = {
  exam: 'Exam',
  quiz: 'Quiz',
  paper: 'Paper',
  project: 'Project',
  presentation: 'Presentation',
  assignment: 'Assignment',
  participation: 'Participation',
  other: 'Other'
};

export interface StandingView {
  total_weight: number;
  graded_weight: number;
  earned: number;
  current_percent: number | null;
}

const WEEKDAY = new Intl.DateTimeFormat('en-US', { weekday: 'short', month: 'short', day: 'numeric', timeZone: 'UTC' });

/** "Wed, Sep 30 · 11:30 AM"; "No date" when there is none. */
export function formatDue(dueDate: string | null | undefined, dueTime?: string | null): string {
  if (!dueDate) return 'No date';
  const day = WEEKDAY.format(new Date(`${dueDate}T00:00:00Z`));
  if (!dueTime) return day;
  const [hour, minute] = dueTime.split(':').map(Number);
  const half = hour >= 12 ? 'PM' : 'AM';
  const shown = hour % 12 === 0 ? 12 : hour % 12;
  return `${day} · ${shown}:${String(minute).padStart(2, '0')} ${half}`;
}

/** Whole days from `today` to the due date (negative when past). Both are
 *  calendar dates ("YYYY-MM-DD"), so time zones cannot shift the count. */
export function daysUntil(dueDate: string, today: string): number {
  const ms = Date.parse(`${dueDate}T00:00:00Z`) - Date.parse(`${today}T00:00:00Z`);
  return Math.round(ms / 86_400_000);
}

export function relativeDue(dueDate: string | null | undefined, today: string): string {
  if (!dueDate) return '';
  const days = daysUntil(dueDate, today);
  if (days === 0) return 'today';
  if (days === 1) return 'tomorrow';
  if (days === -1) return 'yesterday';
  return days > 0 ? `in ${days} days` : `${-days} days ago`;
}

/** The local calendar date, as the date inputs and the API use it. */
export function localToday(now: Date = new Date()): string {
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  return `${now.getFullYear()}-${month}-${day}`;
}

/**
 * Parse a typed percentage: "20", "20%", " 92.5 " or "" (clear).
 * Returns null to clear, a number, or undefined when the text is not a
 * percentage between 0 and `max`.
 */
export function parsePercent(text: string, max = 100): number | null | undefined {
  const trimmed = text.trim().replace(/%$/, '').trim();
  if (!trimmed) return null;
  if (!/^\d{1,3}(?:\.\d+)?$/.test(trimmed)) return undefined;
  const value = Number(trimmed);
  return value <= max ? value : undefined;
}

export function formatPercent(value: number | null | undefined): string {
  if (value === null || value === undefined) return '';
  return Number.isInteger(value) ? String(value) : String(Math.round(value * 100) / 100);
}

/** One line on where the grade stands, or '' when nothing is weighted. */
export function standingText(standing: StandingView): string {
  if (!standing.total_weight) return '';
  const parts: string[] = [];
  if (standing.current_percent === null) {
    parts.push('No grades entered yet');
  } else {
    parts.push(
      `${formatPercent(standing.current_percent)}% so far, over ${formatPercent(standing.graded_weight)}% of the course`
    );
  }
  const remaining = standing.total_weight - standing.graded_weight;
  if (remaining > 0 && standing.current_percent !== null) parts.push(`${formatPercent(remaining)}% still to come`);
  if (Math.abs(standing.total_weight - 100) > 0.01) {
    parts.push(`weights add up to ${formatPercent(standing.total_weight)}%`);
  }
  return parts.join(' · ');
}

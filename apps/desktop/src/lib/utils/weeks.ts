/** Course weeks as the Sources panel shows and edits them. */

export const MAX_WEEK = 52;

export type WeekOrigin = 'user' | 'canvas' | 'filename' | 'syllabus';

/** "2, 3" for display; empty for a source with no week. */
export function formatWeeks(weeks: readonly number[]): string {
  return weeks.join(', ');
}

/**
 * Parse what the user typed: "2, 3", "6-7", "4 5" or "" (no week).
 * Returns the sorted distinct weeks, or null when the text is not a
 * list of weeks between 1 and MAX_WEEK.
 */
export function parseWeeks(text: string): number[] | null {
  const trimmed = text.trim();
  if (!trimmed) return [];
  const weeks = new Set<number>();
  // "6 - 7" is one range; join it before splitting the list on separators.
  const parts = trimmed.replace(/\s*[-–]\s*/g, '-').split(/[\s,;]+/);
  for (const part of parts) {
    if (!part) continue;
    const range = /^(\d{1,2})-(\d{1,2})$/.exec(part);
    const single = /^\d{1,2}$/.exec(part);
    if (range) {
      const low = Math.min(Number(range[1]), Number(range[2]));
      const high = Math.max(Number(range[1]), Number(range[2]));
      if (low < 1 || high > MAX_WEEK) return null;
      for (let week = low; week <= high; week += 1) weeks.add(week);
    } else if (single) {
      const week = Number(part);
      if (week < 1 || week > MAX_WEEK) return null;
      weeks.add(week);
    } else {
      return null;
    }
  }
  return [...weeks].sort((a, b) => a - b);
}

export function sameWeeks(a: readonly number[], b: readonly number[]): boolean {
  return a.length === b.length && a.every((week, index) => week === b[index]);
}

/** Where the shown weeks came from, in the panel's words. */
export function weekOriginLabel(origin: WeekOrigin | null | undefined): string {
  switch (origin) {
    case 'user':
      return 'set by you';
    case 'canvas':
      return 'from the Canvas module';
    case 'filename':
      return 'from the file name';
    case 'syllabus':
      return 'from the syllabus';
    default:
      return 'no week';
  }
}

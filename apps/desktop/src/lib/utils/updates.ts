/**
 * The rules behind update checks (`$lib/stores/updates.svelte`), kept pure
 * so they can be tested without the app shell.
 */

/** How often a launch checks on its own: a few times a day at most. */
export const AUTO_CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000;

/** Whether this launch should check without being asked. */
export function shouldAutoCheck(
  enabled: boolean,
  lastCheckedAt: number | null,
  now: number
): boolean {
  if (!enabled) return false;
  if (lastCheckedAt === null || !Number.isFinite(lastCheckedAt)) return true;
  // A clock moved backwards counts as due, not as "checked in the future".
  return now - lastCheckedAt >= AUTO_CHECK_INTERVAL_MS || now < lastCheckedAt;
}

/** Download progress as a whole percentage, or null while the size is unknown. */
export function percent(downloaded: number, total: number | null): number | null {
  if (!total || total <= 0) return null;
  return Math.min(100, Math.max(0, Math.floor((downloaded / total) * 100)));
}

/** Reads a stored timestamp; anything unreadable counts as never. */
export function parseTimestamp(raw: string | null): number | null {
  if (raw === null || raw.trim() === '') return null;
  const value = Number(raw);
  return Number.isFinite(value) && value > 0 ? value : null;
}

/** The release notes' first paragraph, for a one-line summary. */
export function notesSummary(notes: string | null, max = 160): string {
  if (!notes) return '';
  const first = notes
    .split(/\n\s*\n/)
    .map((part) => part.replace(/^#+\s.*$/gm, '').replace(/^[-*]\s+/gm, '').trim())
    .find((part) => part.length > 0);
  if (!first) return '';
  const line = first.replace(/\s+/g, ' ');
  return line.length > max ? `${line.slice(0, max - 1).trimEnd()}…` : line;
}

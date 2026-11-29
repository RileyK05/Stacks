/** How the Canvas card and a course's sync line describe a sync. */

/**
 * The Canvas site's origin from what a student pastes ("canvas.school.edu",
 * a course page's URL), or null when it is not an https address. The
 * backend and the shell check it again; this only shapes the sign-in URL.
 */
export function canvasOrigin(text: string): string | null {
  const raw = text.trim();
  if (!raw) return null;
  let url: URL;
  try {
    url = new URL(raw.includes('://') ? raw : `https://${raw}`);
  } catch {
    return null;
  }
  const local = url.hostname === 'localhost' || url.hostname === '127.0.0.1';
  if (url.protocol !== 'https:' && !(url.protocol === 'http:' && local)) return null;
  if (!local && !url.hostname.includes('.')) return null;
  return url.origin;
}

export interface CanvasResult {
  added?: number;
  updated?: number;
  unchanged?: number;
  skipped?: { name: string; reason: string }[];
  assignments?: number;
  weeks?: number;
  notes?: string[];
  error?: string | null;
}

export interface CanvasJobState {
  state: 'queued' | 'running' | 'done' | 'failed';
  phase: string;
  done: number;
  total: number;
  error?: string | null;
}

function count(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** "2 new files · 1 updated · 6 assignments · 1 skipped", or the error. */
export function syncSummary(result: CanvasResult | null | undefined): string {
  if (!result) return '';
  if (result.error) return `Last sync failed: ${result.error}`;
  const parts: string[] = [];
  if (result.added) parts.push(count(result.added, 'new file'));
  if (result.updated) parts.push(`${result.updated} updated`);
  if (!result.added && !result.updated) parts.push('No new files');
  if (result.assignments) parts.push(count(result.assignments, 'assignment'));
  if (result.skipped?.length) parts.push(`${result.skipped.length} skipped`);
  return parts.join(' · ');
}

/** "Downloading files 3 of 12", "Reading assignments", "Waiting for another sync". */
export function jobText(job: CanvasJobState | null | undefined): string {
  if (!job) return '';
  if (job.state === 'queued') return 'Waiting for another sync';
  if (job.state !== 'running') return '';
  if (job.total > 0) return `${job.phase} ${Math.min(job.done + 1, job.total)} of ${job.total}`;
  return job.phase || 'Syncing';
}

export function isSyncing(job: CanvasJobState | null | undefined): boolean {
  return job?.state === 'queued' || job?.state === 'running';
}

import { ApiError } from '@stacks/api-client/errors';
import { api } from './client';
import { authorizedGet } from './index';

// Exports on web are browser downloads: the server renders the file and the
// browser saves it wherever the user keeps downloads.

export interface ExportOrigin {
  courseId: string;
  messageId: string;
  itemIndex: number;
}

export interface ExportFile {
  filename: string;
  blob: Blob;
}

export interface SavedExport {
  path: string;
  filename: string;
}

function decodeHeaderFilename(value: string): string | null {
  const extended = value.match(/filename\*\s*=\s*UTF-8''([^;]+)/i)?.[1]?.trim();
  if (extended) {
    try {
      return decodeURIComponent(extended.replace(/^"|"$/g, ''));
    } catch {
      // Try the ordinary filename parameter when the encoded form is malformed.
    }
  }
  const ordinary = value.match(/filename\s*=\s*(?:"([^"]+)"|([^;]+))/i);
  return ordinary?.[1]?.trim() ?? ordinary?.[2]?.trim() ?? null;
}

export function exportFilename(header: string | null, fallback: string): string {
  return (header ? decodeHeaderFilename(header) : null) || fallback;
}

async function responseFile(response: Response, blob: Blob, fallback: string): Promise<ExportFile> {
  if (!blob.size) throw new Error('The export was empty.');
  return { filename: exportFilename(response.headers.get('content-disposition'), fallback), blob };
}

export async function requestArtifactExport(
  courseId: string,
  artifactId: string,
  format: string
): Promise<ExportFile> {
  const result = await api.POST('/courses/{course_id}/artifacts/{artifact_id}/download', {
    params: { path: { course_id: courseId, artifact_id: artifactId } },
    body: { format, path: null },
    parseAs: 'blob'
  });
  if (result.error || !result.data) throw result.error ?? new Error('Could not export this artifact.');
  const blob = result.data as Blob;
  return responseFile(result.response, blob, `artifact.${format}`);
}

export async function requestWorkspaceExport(
  origin: ExportOrigin,
  format: string,
  draft: string | string[][]
): Promise<ExportFile> {
  const result = await api.POST('/courses/{course_id}/artifacts/export-from-message', {
    params: { path: { course_id: origin.courseId } },
    body: {
      format,
      message_id: origin.messageId,
      item_index: origin.itemIndex,
      as_copy: false,
      draft
    },
    parseAs: 'blob'
  });
  if (result.error || !result.data) throw result.error ?? new Error('Could not export this material.');
  const blob = result.data as Blob;
  return responseFile(result.response, blob, `material.${format}`);
}

/** How long a saved file's object URL stays readable. The browser reads
 * it after `click()` returns, and a large file takes a while. */
const OBJECT_URL_LIFETIME_MS = 60_000;

/** Click a temporary download link. It is attached first: older Safari
 * ignores a click on a link outside the document. It is always a download
 * (an empty `download` takes the server's filename), and marked for a full
 * load, so SvelteKit's router never tries to route an `/api/...` address. */
function clickLink(href: string, filename: string | null): void {
  const link = document.createElement('a');
  link.href = href;
  link.download = filename ?? '';
  link.dataset.sveltekitReload = '';
  link.style.display = 'none';
  document.body.append(link);
  link.click();
  link.remove();
}

export function downloadInBrowser(file: ExportFile): void {
  const url = URL.createObjectURL(file.blob);
  clickLink(url, file.filename);
  setTimeout(() => URL.revokeObjectURL(url), OBJECT_URL_LIFETIME_MS);
}

/** Hand an export to the browser as a download. */
export async function deliverExport(file: ExportFile): Promise<SavedExport> {
  downloadInBrowser(file);
  return { path: file.filename, filename: file.filename };
}

/** Courses up to this size (as stored) are read into memory before saving,
 * so a refusal (a rate limit, a damaged file) shows as a message. Larger
 * ones go to the browser's own downloader, which writes to disk as the
 * bytes arrive instead of holding the whole archive in the page. */
export const BUFFERED_COURSE_BYTES = 25 * 1024 * 1024;

export type CourseDownload = SavedExport & { streamed: boolean };

/** The whole course as one `.course` file: every source, chat and study
 * material, in the format the desktop app opens. */
export async function downloadCourse(
  courseId: string,
  courseName: string,
  storedBytes: number
): Promise<CourseDownload> {
  const fallback = `${courseName || 'course'}.course`;
  if (storedBytes > BUFFERED_COURSE_BYTES) {
    // A plain request first: it renews an expired session and checks the
    // course is still there, so the browser's download starts signed in.
    await api.GET('/courses/{course_id}', { params: { path: { course_id: courseId } } });
    clickLink(`/api/courses/${courseId}/archive`, null);
    return { path: fallback, filename: fallback, streamed: true };
  }
  const response = await authorizedGet(`/courses/${courseId}/archive`);
  if (!response.ok) throw await ApiError.fromResponse(response);
  const file = await responseFile(response, await response.blob(), fallback);
  return { ...(await deliverExport(file)), streamed: false };
}

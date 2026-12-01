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

export function downloadInBrowser(file: ExportFile): void {
  const url = URL.createObjectURL(file.blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = file.filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

/** Hand an export to the browser as a download. */
export async function deliverExport(file: ExportFile): Promise<SavedExport> {
  downloadInBrowser(file);
  return { path: file.filename, filename: file.filename };
}

/** The whole course as one `.course` file: every source, chat and study
 * material, in the format the desktop app opens. The file is read into
 * memory before the browser saves it, which is what lets a refusal (a rate
 * limit, a damaged file) be shown as a message instead of saved as a file. */
export async function downloadCourse(courseId: string, courseName: string): Promise<SavedExport> {
  const response = await authorizedGet(`/courses/${courseId}/archive`);
  if (!response.ok) throw await ApiError.fromResponse(response);
  const file = await responseFile(response, await response.blob(), `${courseName || 'course'}.course`);
  return deliverExport(file);
}

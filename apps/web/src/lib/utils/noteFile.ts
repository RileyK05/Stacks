// A pasted note becomes an ordinary source: a Markdown file made in the
// browser and uploaded like any other. The server reads, indexes and cites it
// the same way, so nothing about a typed note is special downstream.

export const NOTE_MAX_CHARS = 200_000;

const UNSAFE = /[\\/:*?"<>|\u0000-\u001f]+/g;

/** A filename the title can live in: no path or reserved characters, no
 * leading dots, a sane length, always `.md`. */
export function noteFilename(title: string): string {
  const cleaned = title
    .normalize('NFKC')
    .replace(UNSAFE, ' ')
    .replace(/\s+/g, ' ')
    .replace(/^(?:\.+\s*)+/, '')
    .slice(0, 80)
    .trim();
  return `${cleaned || 'Note'}.md`;
}

export interface NoteDraft {
  title: string;
  text: string;
}

/** Why this note can't be added yet, or null when it can. */
export function noteProblem(draft: NoteDraft): string | null {
  const text = draft.text.trim();
  if (!text) return 'Write or paste the note first.';
  if (text.length > NOTE_MAX_CHARS) return 'That is too long for one note. Split it, or upload it as a file.';
  return null;
}

export function noteFile(draft: NoteDraft): File {
  const title = draft.title.trim();
  const text = draft.text.trim();
  // The title leads the file as a heading, so answers can cite it by name.
  const body = title && !text.startsWith('#') ? `# ${title}\n\n${text}\n` : `${text}\n`;
  return new File([body], noteFilename(title), { type: 'text/markdown' });
}

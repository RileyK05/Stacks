export interface TranscriptCue {
  start: number;
  end: number;
  text: string;
  label: string;
}

const TIMESTAMP = /(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})/g;
const CUE = /(?:^|\n)(?:\d+\s*\n)?((?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3})\s*-->\s*((?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3})[^\n]*\n(.*?)(?=\n\s*\n|$)/gs;

function seconds(value: string): number {
  TIMESTAMP.lastIndex = 0;
  const match = TIMESTAMP.exec(value.trim());
  if (!match) return 0;
  return (
    Number(match[1] ?? 0) * 3600 +
    Number(match[2]) * 60 +
    Number(match[3]) +
    Number(match[4].padEnd(3, '0').slice(0, 3)) / 1000
  );
}

export function clock(value: number): string {
  const total = Math.max(0, Math.floor(value));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}` : `${minutes}:${String(secs).padStart(2, '0')}`;
}

export function parseTranscript(raw: string): TranscriptCue[] {
  const cues: TranscriptCue[] = [];
  for (const match of raw.matchAll(CUE)) {
    const text = match[3]
      .replace(/<[^>]+>/g, '')
      .split('\n')
      .map((line) => line.trim())
      .filter((line) => line && !/^(NOTE|STYLE|REGION)\b/i.test(line))
      .join(' ')
      .replace(/\s+/g, ' ')
      .trim();
    if (!text) continue;
    const start = seconds(match[1]);
    cues.push({ start, end: seconds(match[2]), text, label: clock(start) });
  }
  return cues;
}

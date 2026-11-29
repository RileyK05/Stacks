export type CollaborationMode = 'watching' | 'driving' | 'handed_off' | 'done' | 'refused';

export interface InteractiveElementLike {
  id: number;
  tag: string;
  label: string;
  href?: string | null;
  is_submit_or_graded?: boolean;
}

/** Normalize a typed address or search phrase into an http(s) URL (mirrors backend normalization). */
export function formatBrowserInputToUrl(raw: string): string {
  const cleaned = raw.trim();
  if (!cleaned) return '';
  if (/^(?:file|javascript|data|vbscript|about):/i.test(cleaned)) {
    return '';
  }
  if (!cleaned.includes('://')) {
    const firstPart = cleaned.split('/', 1)[0] ?? '';
    const looksLikeHost =
      !cleaned.includes(' ') &&
      (firstPart.includes('.') || cleaned.toLowerCase().startsWith('localhost'));
    if (!looksLikeHost) {
      return `https://html.duckduckgo.com/html/?q=${encodeURIComponent(cleaned)}`;
    }
    return `https://${cleaned}`;
  }
  return cleaned;
}

/** Human-readable status badge label and tone for collaboration states. */
export function describeBrowserMode(mode: CollaborationMode): {
  label: string;
  tone: 'neutral' | 'accent' | 'warning' | 'danger' | 'success';
  dot: boolean;
} {
  switch (mode) {
    case 'driving':
      return { label: 'Stacks is driving', tone: 'accent', dot: true };
    case 'handed_off':
      return { label: 'Paused — You have control', tone: 'warning', dot: true };
    case 'done':
      return { label: 'Goal complete', tone: 'success', dot: false };
    case 'refused':
      return { label: 'Academic integrity guardrail', tone: 'danger', dot: false };
    case 'watching':
    default:
      return { label: 'You are browsing', tone: 'neutral', dot: false };
  }
}

/** Filter captured interactive elements by label, tag, href, or numeric id. */
export function filterInteractiveElements<T extends InteractiveElementLike>(
  elements: readonly T[],
  query: string
): T[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return [...elements];
  return elements.filter((el) => {
    const idMatch = `[${el.id}]` === needle || String(el.id) === needle;
    const labelMatch = el.label.toLowerCase().includes(needle);
    const hrefMatch = (el.href ?? '').toLowerCase().includes(needle);
    const tagMatch = el.tag.toLowerCase().includes(needle);
    return idMatch || labelMatch || hrefMatch || tagMatch;
  });
}

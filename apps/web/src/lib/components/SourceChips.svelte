<script lang="ts" module>
  /** What a cited material number resolves to; index n-1 is citation [n]. */
  export interface SourceRef {
    filename: string;
    label: string;
    source_id?: string;
    course_id?: string;
    chunk_id?: string;
  }
</script>

<script lang="ts">
  import { api } from '$lib/api/client';
  import type { components } from '$lib/api/schema';
  import Icon from '@stacks/ui/Icon.svelte';

  interface Props {
    cited: number[];
    sources: (SourceRef | null)[];
  }

  let { cited, sources }: Props = $props();

  const unique = $derived([...new Set(cited)].sort((a, b) => a - b));
  let openIndex = $state<number | null>(null);
  let figures = $state<components['schemas']['FigureView'][]>([]);
  let figuresLoading = $state(false);
  let figuresError = $state('');
  let figureRequest = 0;

  function pageOf(source: SourceRef | undefined): number | null {
    const match = source?.label.match(/^page\s+(\d+)$/i);
    return match ? Number(match[1]) : null;
  }

  async function showFigures(index: number, source: SourceRef | undefined) {
    const page = pageOf(source);
    if (!source?.source_id || !source.course_id || page === null) return;
    if (openIndex === index) {
      openIndex = null;
      return;
    }
    openIndex = index;
    const request = ++figureRequest;
    figuresLoading = true;
    figuresError = '';
    try {
      const { data, error } = await api.GET(
        '/courses/{course_id}/sources/{source_id}/pages/{page_number}/figures',
        {
          params: {
            path: {
              course_id: source.course_id,
              source_id: source.source_id,
              page_number: page
            }
          }
        }
      );
      if (error || !data) throw error ?? new Error('Could not load figures.');
      // Another chip opened while this one loaded: its answer wins.
      if (request !== figureRequest) return;
      figures = data.figures ?? [];
      if (figures.length === 0) figuresError = 'No figures on this page.';
    } catch {
      if (request !== figureRequest) return;
      figures = [];
      figuresError = 'Could not load figures for this page.';
    } finally {
      if (request === figureRequest) figuresLoading = false;
    }
  }
</script>

<div class="flex flex-wrap items-center gap-1.5 text-xs">
  <span class="inline-flex items-center gap-1 text-subtle">
    <Icon name="bookmark" class="h-3.5 w-3.5" /> Based on
  </span>
  {#each unique as n (n)}
    {@const source = sources[n - 1] ?? undefined}
    <span
      class="inline-flex max-w-full items-center gap-1.5 rounded-full border border-line bg-surface-2 py-0.5 pl-0.5 pr-2 text-muted"
      title={source ? `${source.filename} · ${source.label}` : undefined}
    >
      <span class="flex h-4 min-w-4 items-center justify-center rounded-full bg-accent-soft px-1 font-mono text-[10px] font-medium text-accent-text">
        {n}
      </span>
      {#if source}<span class="truncate">{source.filename} · {source.label}</span>{/if}
      {#if source?.source_id && source.course_id && pageOf(source) !== null}
        <button
          type="button"
          onclick={() => void showFigures(n, source)}
          class="rounded-full p-0.5 text-subtle hover:bg-surface hover:text-accent-text"
          aria-label={`Figures on ${source.label} of ${source.filename}`}
          aria-expanded={openIndex === n}
        >
          <Icon name="image" class="h-3 w-3" />
        </button>
      {/if}
    </span>
  {/each}
</div>
{#if openIndex !== null}
  <div class="mt-2 rounded-lg border border-line bg-surface p-2">
    {#if figuresLoading}
      <p class="text-xs text-muted">Loading figures…</p>
    {:else if figuresError}
      <p class="text-xs text-subtle">{figuresError}</p>
    {:else}
      <div class="flex flex-wrap gap-2">
        {#each figures as figure (figure.index)}
          <img
            src={figure.data_url}
            alt={`Figure ${figure.index + 1} on the cited page`}
            class="max-h-28 max-w-40 rounded border border-line object-contain"
          />
        {/each}
      </div>
    {/if}
  </div>
{/if}

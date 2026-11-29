<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { page } from '$app/state';
  import { api } from '$lib/api/client';
  import type { components } from '$lib/api/schema';
  import { APP_TOKEN_HEADER, apiBase, appToken, backendConnected } from '$lib/api/backend';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import SourceOutline from '$lib/components/course/SourceOutline.svelte';
  import { dock } from '$lib/stores/assistantDock.svelte';
  import { parseTranscript } from '$lib/utils/transcript';

  const courseId = page.params.id ?? '';
  const sourceId = page.params.sourceId ?? '';
  const chunkId = page.url.searchParams.get('chunk');
  let filename = $state('Source');
  let mimeType = $state('');
  let previousIndex = $state(false);
  let content = $state('');
  let pageImage = $state('');
  let pageLayout = $state<components['schemas']['PageLayoutView'] | null>(null);
  let pageFigures = $state<components['schemas']['PageFiguresView'] | null>(null);
  let openFigure = $state<components['schemas']['FigureView'] | null>(null);
  let pageNumber = $state(1);
  let selectionText = $state('');
  let readerElement = $state<HTMLElement | null>(null);
  /** null when the server's page count header is unreadable (a cross-origin
   * webview hides it): Next then stays on until the end is hit. */
  let pageCount = $state<number | null>(1);
  let pageLoading = $state(false);
  let passage = $state<components['schemas']['PassageView'] | null>(null);
  let passageLoading = $state(false);
  let markedLine = $state(0);
  let error = $state<unknown>(null);
  let loading = $state(true);
  let alive = true;
  let objectUrl = '';

  const lines = $derived(content.split('\n'));
  const isTranscript = $derived(
    mimeType === 'text/vtt' || mimeType === 'application/x-subrip'
  );
  const cues = $derived(isTranscript ? parseTranscript(content) : []);
  const figures = $derived(pageFigures?.figures ?? []);

  function authorizedGet(path: string): Promise<Response> {
    if (!backendConnected()) throw new Error('The backend is reconnecting. Retry when it is ready.');
    const token = appToken();
    return fetch(`${apiBase()}${path}`, {
      headers: token ? { [APP_TOKEN_HEADER]: token } : undefined
    });
  }

  async function showPage(number: number) {
    pageLoading = true;
    pageLayout = null;
    pageFigures = null;
    openFigure = null;
    try {
      const response = await authorizedGet(
        `/courses/${courseId}/sources/${sourceId}/pages/${number}`
      );
      if (response.status === 404 && pageImage && number > pageNumber) {
        // Walked past the last page of a document whose length we could not read.
        pageCount = pageNumber;
        return;
      }
      if (!response.ok) throw new Error(`Could not render page ${number} (${response.status}).`);
      const bytes = await response.blob();
      if (!alive) return;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      objectUrl = URL.createObjectURL(bytes);
      pageImage = objectUrl;
      pageNumber = number;
      error = null;
      const count = Number(response.headers.get('X-Page-Count'));
      pageCount = count > 0 ? count : null;
      const layoutQuery = chunkId ? `?chunk_id=${encodeURIComponent(chunkId)}` : '';
      try {
        const layoutResponse = await authorizedGet(
          `/courses/${courseId}/sources/${sourceId}/pages/${number}/layout${layoutQuery}`
        );
        pageLayout = layoutResponse.ok
          ? ((await layoutResponse.json()) as components['schemas']['PageLayoutView'])
          : null;
      } catch {
        pageLayout = null;
      }
      try {
        const figuresResponse = await authorizedGet(
          `/courses/${courseId}/sources/${sourceId}/pages/${number}/figures`
        );
        pageFigures = figuresResponse.ok
          ? ((await figuresResponse.json()) as components['schemas']['PageFiguresView'])
          : null;
      } catch {
        pageFigures = null;
      }
    } catch (caught) {
      if (alive) error = caught;
    } finally {
      if (alive) pageLoading = false;
    }
  }

  function percent(value: number, total: number): string {
    return `${(value / Math.max(total, 1)) * 100}%`;
  }

  function actOnSelection(kind: 'explain' | 'flashcard' | 'note') {
    if (!selectionText) return;
    dock.selection = selectionText;
    const prompt =
      kind === 'explain'
        ? 'Explain this passage in context.'
        : kind === 'flashcard'
          ? 'Make a flashcard from this passage.'
          : 'Add this passage to a study note.';
    selectionText = '';
    void dock.ask(prompt);
  }

  async function continuePassage() {
    if (!chunkId || !passage || passage.next_start == null || passageLoading) return;
    const start = passage.next_start;
    passageLoading = true;
    try {
      const { data, error: passageError } = await api.GET(
        '/courses/{course_id}/sources/{source_id}/chunks/{chunk_id}',
        { params: {
          path: { course_id: courseId, source_id: sourceId, chunk_id: chunkId },
          query: { start, max_chars: 8192 }
        } }
      );
      if (passageError) throw passageError;
      if (alive && data && passage) {
        if (data.char_start !== passage.char_end || data.text_length !== passage.text_length) {
          throw new Error('The passage changed. Reopen the source to continue.');
        }
        passage = { ...data, char_start: 0, text: passage.text + data.text };
      }
    } catch (caught) {
      if (alive) error = caught;
    } finally {
      if (alive) passageLoading = false;
    }
  }

  onMount(() => {
    async function load() {
      try {
        const { data: sources, error: listError } = await api.GET('/courses/{course_id}/sources', {
          params: { path: { course_id: courseId } }
        });
        if (listError) throw listError;
        const source = sources?.find((item) => item.source_id === sourceId);
        if (!source) throw new Error('Source not found in this course.');
        filename = source.filename;
        mimeType = source.mime_type;
        previousIndex = !!source.has_index && source.status !== 'indexed';
        if (chunkId) {
          const { data, error: passageError } = await api.GET(
            '/courses/{course_id}/sources/{source_id}/chunks/{chunk_id}',
            { params: {
              path: { course_id: courseId, source_id: sourceId, chunk_id: chunkId },
              query: { max_chars: 8192 }
            } }
          );
          if (passageError) throw passageError;
          passage = data ?? null;
        }
        if (source.mime_type === 'application/pdf') {
          const citedPage = Number(passage?.label.match(/^page (\d+)$/)?.[1] ?? '1');
          await showPage(citedPage);
        } else {
          const response = await authorizedGet(`/courses/${courseId}/sources/${sourceId}/content`);
          if (!response.ok) throw new Error(`Could not open source (${response.status}).`);
          const bytes = await response.arrayBuffer();
          if (!alive) return;
          try {
            content = new TextDecoder('utf-8', { fatal: true }).decode(bytes).replace(/^\uFEFF/, '');
          } catch {
            content = new TextDecoder('windows-1252').decode(bytes);
          }
          if (passage) {
            const first = passage.text.trim().slice(0, 80);
            const offset = first ? content.indexOf(first) : -1;
            if (offset >= 0) markedLine = content.slice(0, offset).split('\n').length;
            else {
              const match = passage.label.match(/^lines (\d+)/);
              if (match) markedLine = Number(match[1]);
            }
            await tick();
            document.getElementById(`line-${markedLine}`)?.scrollIntoView({ block: 'center' });
          }
        }
      } catch (caught) {
        if (alive) error = caught;
      } finally {
        if (alive) loading = false;
      }
    }
    void load();
    const updateSelection = () => {
      const picked = window.getSelection();
      if (!picked || picked.isCollapsed || !readerElement?.contains(picked.anchorNode)) {
        selectionText = '';
        return;
      }
      selectionText = picked.toString().trim().slice(0, 4000);
    };
    document.addEventListener('selectionchange', updateSelection);
    return () => {
      alive = false;
      document.removeEventListener('selectionchange', updateSelection);
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  });
</script>

<div class="mx-auto flex max-w-6xl flex-col gap-4 px-5 py-6">
  <a href={`/courses/${courseId}?tab=sources`} class="inline-flex items-center gap-1.5 self-start text-sm text-muted hover:text-fg">
    <Icon name="chevron-left" class="h-4 w-4" /> Back to course
  </a>
  <div>
    <h1 class="font-display text-2xl text-fg">{filename}</h1>
    {#if previousIndex}<p class="mt-1 text-sm text-muted">Passages come from the last successful index while this source awaits a successful refresh.</p>{/if}
    {#if passage}<p class="mt-1 text-sm text-muted">Cited passage · {passage.label}</p>{/if}
  </div>
  {#if error}<ErrorBanner {error} />{/if}
  {#if loading}<p class="text-sm text-muted">Opening source…</p>{/if}
  {#if !loading}<SourceOutline {courseId} {sourceId} />{/if}
  {#if passage}
    <aside class="rounded-xl border border-accent-line bg-accent-soft p-4 text-sm leading-relaxed text-fg-soft">
      <p class="mb-2 font-semibold text-accent-text">Original passage</p>
      <p class="whitespace-pre-wrap">{passage.text}</p>
      {#if passage.next_start != null}
        <button type="button" onclick={continuePassage} disabled={passageLoading}
          class="mt-3 rounded-lg border border-accent-line px-3 py-1.5 disabled:opacity-40">
          {passageLoading ? 'Loading…' : 'Continue reading'}
        </button>
      {/if}
    </aside>
  {/if}
  <div bind:this={readerElement} class="flex flex-col gap-3">
    {#if selectionText}
      <div class="sticky top-2 z-20 flex flex-wrap items-center gap-2 rounded-xl border border-accent-line bg-surface/95 p-2.5 text-xs shadow-lift backdrop-blur">
        <span class="min-w-0 flex-1 truncate text-muted">Selected: “{selectionText.slice(0, 90)}{selectionText.length > 90 ? '…' : ''}”</span>
        <button type="button" onmousedown={(event) => event.preventDefault()} onclick={() => actOnSelection('explain')} class="rounded-md bg-accent-soft px-2 py-1 font-medium text-accent-text">Explain</button>
        <button type="button" onmousedown={(event) => event.preventDefault()} onclick={() => actOnSelection('flashcard')} class="rounded-md border border-line px-2 py-1 font-medium text-fg-soft">Make flashcard</button>
        <button type="button" onmousedown={(event) => event.preventDefault()} onclick={() => actOnSelection('note')} class="rounded-md border border-line px-2 py-1 font-medium text-fg-soft">Add to note</button>
        <button type="button" onclick={() => (selectionText = '')} class="rounded-md p-1 text-subtle" aria-label="Clear selection"><Icon name="x" class="h-3.5 w-3.5" /></button>
      </div>
    {/if}
    {#if pageImage}
      <div class="flex items-center justify-center gap-4 text-sm text-muted">
        <button type="button" onclick={() => showPage(pageNumber - 1)} disabled={pageNumber <= 1 || pageLoading} class="rounded-lg border border-line px-3 py-1.5 disabled:opacity-40">Previous</button>
        <span>{pageCount === null ? `Page ${pageNumber}` : `Page ${pageNumber} of ${pageCount}`}</span>
        <button type="button" onclick={() => showPage(pageNumber + 1)} disabled={(pageCount !== null && pageNumber >= pageCount) || pageLoading} class="rounded-lg border border-line px-3 py-1.5 disabled:opacity-40">Next</button>
      </div>
      {#if pageLayout && pageLayout.text_layer}
        <div
          class="relative mx-auto w-full max-w-[900px] overflow-hidden rounded-xl border border-line bg-white shadow-card"
          style={`aspect-ratio: ${pageLayout.width} / ${pageLayout.height}`}
          role="document"
        >
          <img src={pageImage} alt={`Page ${pageNumber} of ${filename}`} class="absolute inset-0 h-full w-full object-fill" />
          {#each pageLayout.highlights as box, index (index)}
            <span
              class="pointer-events-none absolute rounded-[2px] bg-warning/35 ring-1 ring-warning/45"
              style={`left:${percent(box.x, pageLayout.width)};top:${percent(box.y, pageLayout.height)};width:${percent(box.width, pageLayout.width)};height:${percent(box.height, pageLayout.height)}`}
            ></span>
          {/each}
          {#each pageLayout.spans as span, index (index)}
            <span
              class="absolute select-text whitespace-pre text-transparent"
              style={`left:${percent(span.x, pageLayout.width)};top:${percent(span.y, pageLayout.height)};width:${percent(span.width, pageLayout.width)};height:${percent(span.height, pageLayout.height)};font-size:1px;line-height:1`}
            >{span.text}{span.space ? ' ' : ''}</span>
          {/each}
        </div>
        <p class="text-center text-xs text-subtle">Select text or a highlighted citation to ask about it.</p>
      {:else}
        <img src={pageImage} alt={`Page ${pageNumber} of ${filename}`} class="mx-auto max-h-[75vh] max-w-full rounded-xl border border-line bg-white object-contain shadow-card" />
        {#if pageLayout && !pageLayout.text_layer}
          <p class="text-center text-xs text-subtle">This page is a scan, so text is not selectable yet. The cited passage is shown above.</p>
        {/if}
      {/if}
      {#if figures.length > 0}
        <section class="rounded-xl border border-line bg-surface p-3">
          <h2 class="mb-2 text-sm font-semibold text-fg">Figures on this page</h2>
          <div class="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {#each figures as figure (figure.index)}
              <button
                type="button"
                onclick={() => (openFigure = figure)}
                class="overflow-hidden rounded-lg border border-line bg-surface-2 p-1 text-left transition-colors hover:border-accent-line"
              >
                <img
                  src={figure.data_url}
                  alt={`Figure ${figure.index + 1} on page ${pageNumber}`}
                  class="max-h-36 w-full rounded object-contain"
                />
              </button>
            {/each}
          </div>
        </section>
      {/if}
    {:else if isTranscript}
      <div class="max-h-[75vh] overflow-auto rounded-xl border border-line bg-surface" role="document">
        {#each cues as cue, index (index)}
          <div
            id={`cue-${index}`}
            class={`flex gap-3 border-b border-line/60 px-4 py-2.5 text-sm last:border-b-0 ${cue.label === passage?.label ? 'bg-accent-soft' : ''}`}
          >
            <a href={`#cue-${index}`} class="w-14 shrink-0 pt-0.5 font-mono text-xs font-semibold text-accent-text">{cue.label}</a>
            <p class="min-w-0 whitespace-pre-wrap text-fg-soft">{cue.text}</p>
          </div>
        {/each}
      </div>
      {#if cues.length === 0}<p class="text-sm text-muted">No transcript cues could be read.</p>{/if}
    {:else if content}
      <div class="max-h-[75vh] overflow-auto rounded-xl border border-line bg-surface py-4 font-mono text-xs leading-6" role="document">
        {#each lines as line, index (index)}
          <div id={`line-${index + 1}`} class={`flex px-4 ${markedLine === index + 1 ? 'bg-accent-soft' : ''}`}>
            <span class="mr-5 w-10 shrink-0 select-none text-right text-subtle">{index + 1}</span>
            <span class="whitespace-pre-wrap break-words">{line || ' '}</span>
          </div>
        {/each}
      </div>
    {/if}
  </div>

  {#if openFigure}
    <div class="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-5" role="dialog" aria-modal="true" aria-label="Figure preview">
      <div class="flex max-h-full max-w-4xl flex-col gap-2 rounded-xl border border-line bg-surface p-3 shadow-lift">
        <div class="flex items-center justify-between gap-3">
          <p class="text-sm font-medium text-fg">Page {pageNumber} · figure {openFigure.index + 1}</p>
          <button type="button" onclick={() => (openFigure = null)} class="rounded-md p-1 text-muted hover:bg-surface-2 hover:text-fg" aria-label="Close figure">
            <Icon name="x" class="h-4 w-4" />
          </button>
        </div>
        <img src={openFigure.data_url} alt={`Figure ${openFigure.index + 1} on page ${pageNumber}`} class="max-h-[75vh] max-w-full rounded object-contain" />
      </div>
    </div>
  {/if}
</div>

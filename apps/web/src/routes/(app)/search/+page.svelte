<script lang="ts">
  import { onDestroy, onMount, tick } from 'svelte';
  import { afterNavigate, replaceState } from '$app/navigation';
  import { page } from '$app/state';
  import { placeParam } from '$lib/utils/navigation';
  import { api } from '$lib/api/client';
  import Button from '@stacks/ui/Button.svelte';
  import EmptyState from '@stacks/ui/EmptyState.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '@stacks/ui/Icon.svelte';
  import Skeleton from '@stacks/ui/Skeleton.svelte';
  import { dock } from '$lib/stores/assistantDock.svelte';
  import { commandPalette } from '$lib/stores/command.svelte';
  import { timeAgo } from '@stacks/ui/format';
  import {
    highlightParts,
    SEARCH_KIND_ICONS,
    SEARCH_KIND_LABELS,
    SEARCH_KIND_PLURALS,
    SEARCH_KINDS,
    searchHref,
    type SearchHit,
    type SearchKind
  } from '$lib/utils/search';

  const KIND_HINTS: Record<SearchKind, string> = {
    course: 'Find a course by name and open its workspace.',
    source: 'PDFs, slides, readings, and notes, searchable by file name or type.',
    passage: 'Exact passages inside your readings, slides, and notes.',
    chat: 'Saved course chats, including the words inside their messages.',
    artifact: 'Study guides, decks, sheets, quizzes, and flashcards.',
    assessment: 'Exams, papers, labs, and everything with a due date.',
    assistant: 'Conversations with the assistant across your whole library.',
    note: 'What the assistant remembers about how you like to study.'
  };

  const initialQuery = (placeParam('q', page.url, page.state) ?? '').slice(0, 200);
  let query = $state(initialQuery);
  let results = $state<SearchHit[]>([]);
  let loading = $state(Boolean(initialQuery.trim()));
  let error = $state<unknown>(null);
  let filter = $state<'all' | SearchKind>('all');
  let searchedFor = $state('');
  let input = $state<HTMLInputElement | null>(null);
  let requestSeq = 0;
  let disposed = false;

  $effect(() => {
    const current = query;
    const timer = setTimeout(() => void load(current), 180);
    return () => clearTimeout(timer);
  });

  onMount(() => {
    if (!query) void tick().then(() => input?.focus());
  });

  onDestroy(() => {
    disposed = true;
  });

  afterNavigate((navigation) => {
    if (navigation.to?.url.pathname !== '/search') return;
    const next = (placeParam('q', navigation.to.url, page.state) ?? '').slice(0, 200);
    if (next !== query) query = next;
  });

  async function load(value: string) {
    const trimmed = value.trim();
    if (!trimmed) {
      requestSeq += 1;
      results = [];
      searchedFor = '';
      loading = false;
      error = null;
      return;
    }
    const seq = ++requestSeq;
    loading = true;
    error = null;
    try {
      const { data, error: err } = await api.GET('/search', {
        params: { query: { q: trimmed, limit: 25 } }
      });
      if (disposed || seq !== requestSeq) return;
      if (err || !data) throw err ?? new Error('unexpected empty response');
      results = data.results;
      searchedFor = data.query;
      const url = new URL(page.url);
      url.searchParams.set('q', data.query);
      if (location.search !== url.search || page.state.q !== data.query) replaceState(url, { ...page.state, q: data.query });
    } catch (caught) {
      if (disposed || seq !== requestSeq) return;
      results = [];
      searchedFor = trimmed;
      error = caught;
    } finally {
      if (!disposed && seq === requestSeq) loading = false;
    }
  }

  function submit(event: SubmitEvent) {
    event.preventDefault();
    updateAddress();
    void load(query);
  }

  function updateAddress() {
    const url = new URL(page.url);
    const trimmed = query.trim();
    if (trimmed) url.searchParams.set('q', trimmed);
    else url.searchParams.delete('q');
    if (location.search !== url.search || page.state.q !== trimmed) replaceState(url, { ...page.state, q: trimmed });
  }

  function pick(value: string) {
    query = value;
    updateAddress();
    void tick().then(() => input?.focus());
  }

  function clear() {
    query = '';
    filter = 'all';
    updateAddress();
    void tick().then(() => input?.focus());
  }

  const counts = $derived.by(() => {
    const map = new Map<SearchKind, number>();
    for (const kind of SEARCH_KINDS) map.set(kind, 0);
    for (const hit of results) map.set(hit.kind, (map.get(hit.kind) ?? 0) + 1);
    return map;
  });

  const visible = $derived(
    filter === 'all' ? results : results.filter((hit) => hit.kind === filter)
  );

  const groups = $derived.by(() => {
    const map = new Map<SearchKind, SearchHit[]>();
    for (const hit of visible) {
      map.set(hit.kind, [...(map.get(hit.kind) ?? []), hit]);
    }
    return SEARCH_KINDS.flatMap((kind) => {
      const hits = map.get(kind);
      return hits && hits.length > 0 ? [{ kind, hits }] : [];
    });
  });

  const availableFilters = $derived(
    SEARCH_KINDS.filter((kind) => (counts.get(kind) ?? 0) > 0)
  );

  function highlightQuery(): string {
    return searchedFor || query.trim();
  }
</script>

<svelte:head><title>Search · Stacks</title></svelte:head>

<div class="flex flex-col gap-6">
  <header class="flex flex-col gap-4">
    <div class="flex items-center gap-2 text-[13px] text-subtle">
      <Icon name="search" class="h-3.5 w-3.5" />
      <span>Search everything in your account</span>
      <span class="text-line-strong">/</span>
      <button type="button" onclick={() => commandPalette.show()} class="font-medium text-accent-text hover:underline">
        Ctrl K from anywhere
      </button>
    </div>
    <div class="max-w-2xl">
      <h1 class="font-display text-[2rem] font-medium leading-tight tracking-tight text-fg sm:text-4xl">Find anything</h1>
      <p class="mt-2 text-[15px] leading-relaxed text-muted">
        Search courses, files and the passages inside them, saved chats, study materials, assessments, assistant notes, and the words inside them.
      </p>
    </div>

    <form onsubmit={submit} class="relative">
      <label for="library-search" class="sr-only">Search your library</label>
      <div class="flex items-center gap-3 rounded-2xl border border-line-strong bg-surface px-4 py-2.5 shadow-card transition-[border-color,box-shadow] focus-within:border-accent focus-within:ring-3 focus-within:ring-accent/15">
        <Icon name="search" class="h-5 w-5 shrink-0 text-subtle" />
        <input
          id="library-search"
          bind:this={input}
          bind:value={query}
          type="search"
          autocomplete="off"
          spellcheck="false"
          maxlength={200}
          aria-label="Search your library"
          placeholder="Try a topic, a file name, a chat title, or a deadline…"
          class="min-w-0 flex-1 bg-transparent py-1 text-[16px] text-fg placeholder:text-subtle focus:outline-none [&::-webkit-search-cancel-button]:hidden"
        />
        {#if query}
          <button type="button" onclick={clear} class="rounded-md p-1 text-subtle hover:bg-surface-2 hover:text-fg" aria-label="Clear search">
            <Icon name="x" class="h-4 w-4" />
          </button>
        {/if}
        <Button type="submit" size="sm" variant="secondary" class="hidden sm:inline-flex">
          Search <kbd class="rounded border border-line bg-surface-2 px-1 font-sans text-[10px] text-subtle">↵</kbd>
        </Button>
      </div>
    </form>

    {#if results.length > 0}
      <div class="flex flex-wrap items-center gap-1.5" role="group" aria-label="Filter results">
        <button
          type="button"
          onclick={() => (filter = 'all')}
          class={`rounded-full px-2.5 py-1 text-[12px] font-medium transition-colors ${
            filter === 'all' ? 'bg-accent-soft text-accent-text ring-1 ring-inset ring-accent-line/60' : 'bg-surface-2 text-muted hover:text-fg'
          }`}
        >
          All <span class="ml-0.5 text-[11px] opacity-70">{results.length}</span>
        </button>
        {#each availableFilters as kind (kind)}
          <button
            type="button"
            onclick={() => (filter = kind)}
            class={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[12px] font-medium transition-colors ${
              filter === kind ? 'bg-accent-soft text-accent-text ring-1 ring-inset ring-accent-line/60' : 'bg-surface-2 text-muted hover:text-fg'
            }`}
          >
            <Icon name={SEARCH_KIND_ICONS[kind]} class="h-3.5 w-3.5" />
            {SEARCH_KIND_PLURALS[kind]}
            <span class="text-[11px] opacity-70">{counts.get(kind)}</span>
          </button>
        {/each}
      </div>
    {/if}
  </header>

  {#if error}
    <ErrorBanner {error} />
  {:else if loading && results.length === 0}
    <div class="flex flex-col gap-3">
      {#each [0, 1, 2, 3] as row (row)}
        <div class="flex items-start gap-3 rounded-2xl border border-line bg-surface p-4 shadow-card">
          <Skeleton class="h-9 w-9 rounded-xl" />
          <div class="flex flex-1 flex-col gap-2">
            <Skeleton class="h-4 w-2/5" />
            <Skeleton class="h-3 w-3/5" />
          </div>
        </div>
      {/each}
    </div>
  {:else if !query.trim()}
    <section class="rounded-2xl border border-line bg-surface p-5 shadow-card sm:p-6">
      <div class="flex items-start gap-3">
        <span class="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-accent-soft text-accent-text ring-1 ring-accent-line/50">
          <Icon name="search" class="h-4 w-4" />
        </span>
        <div>
          <h2 class="text-[15px] font-semibold text-fg">One search across your whole library</h2>
          <p class="mt-1 max-w-2xl text-sm leading-relaxed text-muted">
            Search only reads your own account and never calls a model. Results point to the exact file, chat, study material, or deadline that matched.
          </p>
        </div>
      </div>
      <div class="mt-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {#each SEARCH_KINDS as kind (kind)}
          <button
            type="button"
            onclick={() => input?.focus()}
            class="group rounded-xl border border-line bg-bg/50 p-3.5 text-left transition-all hover:-translate-y-px hover:border-accent-line hover:bg-surface hover:shadow-card"
          >
            <span class="flex h-8 w-8 items-center justify-center rounded-lg bg-surface-2 text-muted ring-1 ring-line group-hover:text-accent-text">
              <Icon name={SEARCH_KIND_ICONS[kind]} class="h-4 w-4" />
            </span>
            <p class="mt-2.5 text-[13px] font-semibold text-fg">{SEARCH_KIND_PLURALS[kind]}</p>
            <p class="mt-0.5 text-xs leading-relaxed text-subtle">{KIND_HINTS[kind]}</p>
          </button>
        {/each}
      </div>
      <div class="mt-5 flex flex-wrap items-center gap-2 border-t border-line pt-4 text-[12px] text-subtle">
        <span class="font-medium text-muted">Try</span>
        {#each ['syllabus', 'lab report', 'midterm', 'notes'] as example (example)}
          <button type="button" onclick={() => pick(example)} class="rounded-full bg-surface-2 px-2.5 py-1 text-muted transition-colors hover:bg-surface-3 hover:text-fg">
            {example}
          </button>
        {/each}
      </div>
    </section>
  {:else if visible.length === 0}
    {#if filter === 'all'}
      <EmptyState
        icon="search"
        title={`No matches for “${searchedFor}”`}
        message="Try a shorter phrase, a file name, or a word you know is in a chat or study guide. You can also ask the assistant to look for it."
      >
        <div class="flex flex-wrap justify-center gap-2">
          <Button variant="secondary" size="sm" onclick={clear}>Clear search</Button>
          <Button size="sm" onclick={() => dock.ask(query)}>
            <Icon name="sparkles" class="h-3.5 w-3.5" /> Ask Stacks instead
          </Button>
        </div>
      </EmptyState>
    {:else}
      <EmptyState
        icon={SEARCH_KIND_ICONS[filter]}
        title={`No ${SEARCH_KIND_LABELS[filter].toLowerCase()} matches`}
        message={`“${searchedFor}” matched other parts of your library. Show every result to keep looking.`}
      >
        <Button variant="secondary" size="sm" onclick={() => (filter = 'all')}>Show all results</Button>
      </EmptyState>
    {/if}
  {:else}
    <div class="flex items-center justify-between gap-3">
      <p class="text-[13px] text-muted">
        {visible.length}
        {visible.length === 1 ? 'result' : 'results'} for <span class="font-medium text-fg">“{searchedFor}”</span>
      </p>
      {#if loading}<span class="text-[12px] text-subtle">Searching…</span>{/if}
    </div>

    <div class="flex flex-col gap-8">
      {#each groups as group (group.kind)}
        <section>
          <div class="mb-2.5 flex items-center justify-between gap-3">
            <h2 class="flex items-center gap-2 text-[13px] font-semibold uppercase tracking-[0.1em] text-subtle">
              <Icon name={SEARCH_KIND_ICONS[group.kind]} class="h-3.5 w-3.5" />
              {SEARCH_KIND_PLURALS[group.kind]}
            </h2>
            <span class="text-[11px] text-subtle">{group.hits.length}</span>
          </div>
          <div class="flex flex-col gap-2">
            {#each group.hits as hit (`${hit.kind}:${hit.target_id}`)}
              <a
                href={searchHref(hit)}
                class="group flex items-start gap-3.5 rounded-xl border border-line bg-surface p-3.5 shadow-card transition-all hover:-translate-y-px hover:border-accent-line hover:shadow-lift sm:p-4"
              >
                <span class="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-surface-2 text-muted ring-1 ring-line transition-colors group-hover:bg-accent-soft group-hover:text-accent-text group-hover:ring-accent-line/50">
                  <Icon name={SEARCH_KIND_ICONS[hit.kind]} class="h-4 w-4" />
                </span>
                <span class="min-w-0 flex-1">
                  <span class="flex flex-wrap items-baseline gap-x-2 gap-y-1">
                    <span class="min-w-0 text-[14px] font-semibold leading-snug text-fg group-hover:text-accent-text">
                      {#each highlightParts(hit.title, highlightQuery()) as part, index (index)}
                        {#if part.match}<mark class="rounded-[2px] bg-accent-soft px-0.5 text-accent-text">{part.text}</mark>{:else}{part.text}{/if}
                      {/each}
                    </span>
                    {#if hit.course_name}
                      <span class="text-[11px] text-subtle">{hit.course_name}</span>
                    {/if}
                  </span>
                  {#if hit.snippet}
                    <span class="mt-1 line-clamp-2 text-[13px] leading-relaxed text-muted">
                      {#each highlightParts(hit.snippet, highlightQuery()) as part, index (index)}
                        {#if part.match}<mark class="rounded-[2px] bg-accent-soft px-0.5 text-accent-text">{part.text}</mark>{:else}{part.text}{/if}
                      {/each}
                    </span>
                  {/if}
                  {#if hit.updated_at}
                    <span class="mt-1.5 block text-[11px] text-subtle">{SEARCH_KIND_LABELS[hit.kind]} · updated {timeAgo(hit.updated_at)}</span>
                  {/if}
                </span>
                <Icon name="arrow-up-right" class="mt-1 h-4 w-4 shrink-0 text-subtle opacity-0 transition-opacity group-hover:opacity-100" />
              </a>
            {/each}
          </div>
        </section>
      {/each}
    </div>
  {/if}
</div>

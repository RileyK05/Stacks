<script lang="ts">
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import EmptyState from '@stacks/ui/EmptyState.svelte';
  import PageHeader from '@stacks/ui/PageHeader.svelte';
  import Spinner from '@stacks/ui/Spinner.svelte';
  import { humanize } from '@stacks/ui/labels';
  import { api, type Schemas } from '$lib/api';
  import ProblemNotice from '$lib/components/ProblemNotice.svelte';
  import { problemFrom, type Problem } from '$lib/errors';

  // Searches course names, file names, passages, chats and study material
  // in this account only. It never calls a model.

  const query = $derived(page.url.searchParams.get('q') ?? '');
  let text = $state(page.url.searchParams.get('q') ?? '');
  let results = $state<Schemas['SearchHitView'][] | null>(null);
  let busy = $state(false);
  let problem = $state<Problem | null>(null);

  async function run(q: string) {
    if (!q.trim()) {
      results = null;
      return;
    }
    busy = true;
    problem = null;
    try {
      const { data } = await api.GET('/search', { params: { query: { q, limit: 20 } } });
      results = data?.results ?? [];
    } catch (err) {
      problem = problemFrom(err);
    } finally {
      busy = false;
    }
  }

  $effect(() => {
    void run(query);
  });

  function submit(event: SubmitEvent) {
    event.preventDefault();
    void goto(`/search?q=${encodeURIComponent(text.trim())}`, { keepFocus: true });
  }

  function href(hit: Schemas['SearchHitView']): string | null {
    if (!hit.course_id) return null;
    const tab = hit.kind === 'chat' ? 'chat' : hit.kind === 'source' || hit.kind === 'passage' ? 'sources' : null;
    return `/courses/${hit.course_id}${tab ? `?tab=${tab}` : ''}`;
  }
</script>

<svelte:head><title>Search · Stacks</title></svelte:head>

<PageHeader title="Search" description="Courses, files, passages and chats across your account." />

<form class="mt-6 max-w-xl" onsubmit={submit} role="search">
  <input
    class="w-full rounded-xl border border-line bg-surface px-4 py-2.5 text-sm text-fg placeholder:text-subtle focus:border-accent focus:outline-none"
    type="search"
    placeholder="Search everything"
    aria-label="Search"
    maxlength={200}
    bind:value={text}
  />
</form>

<div class="mt-6 max-w-3xl">
  <ProblemNotice {problem} />
  {#if busy}
    <div class="flex justify-center py-8"><Spinner /></div>
  {:else if results && results.length === 0}
    <EmptyState title="No matches" message={`Nothing matches “${query}”.`} icon="search" />
  {:else if results}
    <ul class="divide-y divide-line rounded-xl border border-line bg-surface">
      {#each results as hit (hit.kind + hit.target_id)}
        {@const link = href(hit)}
        <li class="px-4 py-3">
          <svelte:element this={link ? 'a' : 'div'} href={link} class="block {link ? 'group' : ''}">
            <div class="flex items-baseline gap-2">
              <span class="text-xs uppercase tracking-wide text-subtle">{humanize(hit.kind)}</span>
              <span class="truncate text-sm font-medium text-fg group-hover:text-accent-text">{hit.title}</span>
            </div>
            {#if hit.snippet}<p class="mt-1 line-clamp-2 text-xs text-muted">{hit.snippet}</p>{/if}
            {#if hit.course_name}<p class="mt-1 text-xs text-subtle">{hit.course_name}</p>{/if}
          </svelte:element>
        </li>
      {/each}
    </ul>
  {/if}
</div>

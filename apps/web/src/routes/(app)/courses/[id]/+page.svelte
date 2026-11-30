<script lang="ts">
  import { page } from '$app/state';
  import { goto } from '$app/navigation';
  import Monogram from '@stacks/ui/Monogram.svelte';
  import Spinner from '@stacks/ui/Spinner.svelte';
  import { formatBytes } from '@stacks/ui/format';
  import { plural } from '@stacks/ui/labels';
  import { api, type Schemas } from '$lib/api';
  import ChatPanel from '$lib/components/ChatPanel.svelte';
  import ProblemNotice from '$lib/components/ProblemNotice.svelte';
  import SourcesPanel from '$lib/components/SourcesPanel.svelte';
  import StudyPanel from '$lib/components/StudyPanel.svelte';
  import { problemFrom, status, type Problem } from '$lib/errors';

  const tabs = [
    { id: 'chat', label: 'Ask' },
    { id: 'sources', label: 'Files' },
    { id: 'study', label: 'Study' }
  ] as const;
  type Tab = (typeof tabs)[number]['id'];

  const courseId = $derived(page.params.id ?? '');
  const tab = $derived<Tab>(tabs.some((t) => t.id === page.url.searchParams.get('tab')) ? (page.url.searchParams.get('tab') as Tab) : 'chat');

  let course = $state<Schemas['CourseView'] | null>(null);
  let missing = $state(false);
  let problem = $state<Problem | null>(null);

  async function load(id: string) {
    try {
      const { data } = await api.GET('/courses/{course_id}', { params: { path: { course_id: id } } });
      course = data ?? null;
    } catch (err) {
      // Another account's course is "not found", like one that never existed.
      if (status(err) === 404 || status(err) === 422) missing = true;
      else problem = problemFrom(err);
    }
  }

  $effect(() => {
    course = null;
    missing = false;
    void load(courseId);
  });

  function show(next: Tab) {
    const url = new URL(page.url);
    url.searchParams.set('tab', next);
    void goto(url.pathname + url.search, { replaceState: true, keepFocus: true, noScroll: true });
  }
</script>

<svelte:head><title>{course?.name ?? 'Course'} · Stacks</title></svelte:head>

{#if missing}
  <div class="py-16 text-center">
    <h1 class="font-display text-2xl font-semibold text-fg">Course not found</h1>
    <a class="mt-4 inline-block text-sm text-accent-text hover:underline" href="/">Back to my courses</a>
  </div>
{:else if problem}
  <ProblemNotice {problem} />
{:else if !course}
  <div class="flex justify-center py-16"><Spinner /></div>
{:else}
  <header class="flex items-center gap-4">
    <Monogram name={course.name} size="lg" />
    <div class="min-w-0">
      <h1 class="truncate font-display text-2xl font-semibold text-fg">{course.name}</h1>
      <p class="text-sm text-muted">{plural(course.source_count, 'file')} · {formatBytes(course.stored_bytes)} in the cloud</p>
    </div>
  </header>

  <div class="mt-6 flex gap-1 border-b border-line" role="tablist">
    {#each tabs as t (t.id)}
      <button
        role="tab"
        aria-selected={tab === t.id}
        class="-mb-px border-b-2 px-3 py-2 text-sm font-medium {tab === t.id
          ? 'border-accent text-fg'
          : 'border-transparent text-muted hover:text-fg'}"
        onclick={() => show(t.id)}
      >
        {t.label}
      </button>
    {/each}
  </div>

  <div class="mt-6" role="tabpanel">
    {#key courseId + tab}
      {#if tab === 'chat'}
        <ChatPanel {courseId} />
      {:else if tab === 'sources'}
        <SourcesPanel {courseId} onchange={() => load(courseId)} />
      {:else}
        <StudyPanel {courseId} />
      {/if}
    {/key}
  </div>
{/if}

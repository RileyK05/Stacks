<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { api } from '$lib/api/client';
  import type { components, paths } from '$lib/api/schema';
  import Button from '$lib/components/Button.svelte';
  import EmptyState from '$lib/components/EmptyState.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon, { type IconName } from '$lib/components/Icon.svelte';
  import Monogram from '$lib/components/Monogram.svelte';
  import PageHeader from '$lib/components/PageHeader.svelte';
  import Skeleton from '$lib/components/Skeleton.svelte';
  import StudyQueue from '$lib/components/StudyQueue.svelte';
  import { KIND_ICONS, KIND_LABELS, type ArtifactKind } from '$lib/stores/artifact.svelte';
  import { dock } from '$lib/stores/assistantDock.svelte';
  import { commandPalette } from '$lib/stores/command.svelte';
  import { formatDue, daysUntil, localToday, relativeDue } from '$lib/utils/assessments';
  import { timeAgo } from '$lib/utils/format';
  import { plural } from '$lib/utils/labels';

  type Overview = components['schemas']['LibraryOverview'];
  type LibraryCourse = components['schemas']['LibraryCourseView'];
  type QueueView = components['schemas']['StudyQueue'];

  type SortMode = 'recent' | 'name' | 'due';
  type ViewMode = 'grid' | 'list';

  interface RecentItem {
    key: string;
    title: string;
    context: string;
    detail: string;
    href: string;
    icon: IconName;
    updatedAt: string | null;
  }

  let overview = $state<Overview | null>(null);
  let queue = $state<QueueView | null>(null);
  const queueItems = $derived(queue?.items ?? []);
  let loading = $state(true);
  let error = $state<unknown>(null);
  let newName = $state('');
  let creating = $state(false);
  let createError = $state<unknown>(null);
  let showCreate = $state(false);
  let importing = $state(false);
  let importInput = $state<HTMLInputElement | null>(null);
  let ask = $state('');
  let search = $state('');
  let courseFilter = $state('');
  let sortBy = $state<SortMode>('recent');
  let view = $state<ViewMode>('grid');
  let today = $state(localToday());

  onMount(() => {
    load()
      .then(() => {
        if (showCreate) void tick().then(() => document.getElementById('new-course-name')?.focus());
      })
      .catch((err) => {
        error = err;
        loading = false;
      });
  });

  $effect(() => {
    if (page.url.searchParams.get('new') === '1') showCreate = true;
  });

  async function load() {
    loading = true;
    error = null;
    try {
      const [overviewResult, queueResult] = await Promise.all([
        api.GET('/overview'),
        api.GET('/study/queue', { params: { query: { days: 7, limit: 5 } } })
      ]);
      if (overviewResult.error || !overviewResult.data) {
        throw overviewResult.error ?? new Error('unexpected empty response');
      }
      overview = overviewResult.data;
      queue = queueResult.data ?? null;
      today = localToday();
    } finally {
      loading = false;
    }
  }

  function kindIcon(kind: string): IconName {
    return KIND_ICONS[kind as ArtifactKind] ?? 'package';
  }

  const recent = $derived.by<RecentItem[]>(() => {
    if (!overview) return [];
    const items: RecentItem[] = [
      ...overview.recent_chats
        .filter((chat) => chat.message_count > 0)
        .map((chat) => ({
          key: `chat:${chat.conversation_id}`,
          title: chat.title || 'New chat',
          context: chat.course_name,
          detail: plural(chat.message_count, 'message'),
          href: `/courses/${chat.course_id}?chat=${chat.conversation_id}`,
          icon: 'message-square' as const,
          updatedAt: chat.updated_at
        })),
      ...overview.recent_artifacts.map((artifact) => ({
        key: `artifact:${artifact.artifact_id}`,
        title: artifact.title,
        context: artifact.course_name,
        detail: KIND_LABELS[artifact.kind as ArtifactKind] ?? 'Study material',
        href: `/courses/${artifact.course_id}/artifacts/${artifact.artifact_id}`,
        icon: kindIcon(artifact.kind),
        updatedAt: artifact.updated_at
      })),
      ...overview.recent_threads
        .filter((thread) => thread.message_count > 0)
        .map((thread) => ({
          key: `thread:${thread.thread_id}`,
          title: thread.title || 'Assistant chat',
          context: 'Assistant',
          detail: plural(thread.message_count, 'message'),
          href: `/assistant?chat=${thread.thread_id}`,
          icon: 'sparkles' as const,
          updatedAt: thread.updated_at
        }))
    ];
    return items
      .sort((a, b) => Date.parse(b.updatedAt ?? '') - Date.parse(a.updatedAt ?? ''))
      .slice(0, 6);
  });

  const dueThisWeek = $derived(
    overview?.upcoming.filter((item) => item.due_date && daysUntil(item.due_date, today) <= 7).length ?? 0
  );

  const filteredCourses = $derived.by<LibraryCourse[]>(() => {
    if (!overview) return [];
    const term = courseFilter.trim().toLowerCase();
    const list = overview.courses.filter((course) => !term || course.name.toLowerCase().includes(term));
    return [...list].sort((a, b) => {
      if (sortBy === 'name') return a.name.localeCompare(b.name, undefined, { sensitivity: 'base' });
      if (sortBy === 'due') {
        const aDue = a.next_due ?? '9999-99-99';
        const bDue = b.next_due ?? '9999-99-99';
        return aDue.localeCompare(bDue) || a.name.localeCompare(b.name);
      }
      return (
        Date.parse(b.last_activity_at ?? b.created_at ?? '') -
        Date.parse(a.last_activity_at ?? a.created_at ?? '')
      );
    });
  });

  function submitSearch(event: SubmitEvent) {
    event.preventDefault();
    const text = search.trim();
    if (!text) {
      commandPalette.show();
      return;
    }
    void goto(`/search?q=${encodeURIComponent(text)}`);
  }

  function askAssistant(event: SubmitEvent) {
    event.preventDefault();
    const text = ask.trim();
    if (text) void goto(`/assistant?ask=${encodeURIComponent(text.slice(0, 2000))}`);
  }

  function toggleCreate() {
    showCreate = !showCreate;
    if (showCreate) void tick().then(() => document.getElementById('new-course-name')?.focus());
  }

  type ImportBody = NonNullable<
    paths['/courses/import']['post']['requestBody']
  >['content']['multipart/form-data'];

  async function importCourse(file: File) {
    importing = true;
    createError = null;
    try {
      const form = new FormData();
      form.append('file', file);
      const { data, error: err } = await api.POST('/courses/import', {
        body: form as unknown as ImportBody
      });
      if (err || !data) throw err ?? new Error('unexpected empty response');
      await goto(`/courses/${data.course.course_id}`);
    } catch (caught) {
      createError = caught;
      showCreate = true;
    } finally {
      importing = false;
      if (importInput) importInput.value = '';
    }
  }

  async function createCourse(event: SubmitEvent) {
    event.preventDefault();
    const name = newName.trim();
    if (!name || creating) return;
    creating = true;
    createError = null;
    try {
      const { data, error: err } = await api.POST('/courses', { body: { name } });
      if (err || !data) throw err ?? new Error('unexpected empty response');
      newName = '';
      await goto(`/courses/${data.course_id}`);
    } catch (caught) {
      createError = caught;
    } finally {
      creating = false;
    }
  }

  function courseActivity(course: LibraryCourse): string {
    if (course.last_activity_at) return `Active ${timeAgo(course.last_activity_at)}`;
    return `Created ${timeAgo(course.created_at)}`;
  }
</script>

<svelte:head><title>Your library · Stacks</title></svelte:head>

<PageHeader
  title="Your library"
  eyebrow="Stacks"
  description="Every course, source, saved chat, study material, and deadline — all on this computer, all searchable."
>
  {#snippet actions()}
    {#if !loading && !error}
      <input
        bind:this={importInput}
        type="file"
        accept=".course"
        class="hidden"
        onchange={(event) => {
          const file = event.currentTarget.files?.[0];
          if (file) void importCourse(file);
        }}
      />
      <Button variant="secondary" loading={importing} onclick={() => importInput?.click()} title="Open a .course file exported from this app">
        <Icon name="upload-cloud" class="h-4 w-4" /> Import
      </Button>
      {#if overview && overview.courses.length > 0}
        <Button onclick={toggleCreate} variant={showCreate ? 'secondary' : 'primary'}>
          <Icon name={showCreate ? 'x' : 'plus'} class="h-4 w-4" />
          {showCreate ? 'Cancel' : 'New course'}
        </Button>
      {/if}
    {/if}
  {/snippet}
</PageHeader>

{#if error}
  <ErrorBanner {error} />
{:else if loading || !overview}
  <div class="flex flex-col gap-8">
    <div class="grid gap-4 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
      <Skeleton class="h-64 rounded-2xl" />
      <Skeleton class="h-64 rounded-2xl" />
    </div>
    <div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
      {#each [0, 1, 2] as i (i)}<Skeleton class="h-40 rounded-2xl" />{/each}
    </div>
  </div>
{:else}
  <div class="flex flex-col gap-10">
    <!-- Search and what is next -->
    <section class="grid gap-4 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
      <div class="library-hero relative overflow-hidden rounded-2xl border border-line bg-surface p-5 shadow-card sm:p-7">
        <div class="relative z-10">
          <p class="text-[11px] font-semibold uppercase tracking-[0.14em] text-accent-text">Find what you need</p>
          <h2 class="mt-2 max-w-xl font-display text-[1.65rem] font-medium leading-tight tracking-tight text-fg sm:text-[2rem]">
            Your whole library, one search away.
          </h2>
          <p class="mt-2 max-w-lg text-[14px] leading-relaxed text-muted">
            Look inside files, saved chats, study guides, and deadlines. Every result points to the exact place it came from.
          </p>

          <form onsubmit={submitSearch} class="mt-5 flex items-center gap-2 rounded-xl border border-line-strong bg-surface p-1.5 pl-3 shadow-card transition-[border-color,box-shadow] focus-within:border-accent focus-within:ring-3 focus-within:ring-accent/15">
            <Icon name="search" class="h-4 w-4 shrink-0 text-subtle" />
            <label for="home-search" class="sr-only">Search your library</label>
            <input
              id="home-search"
              bind:value={search}
              type="search"
              autocomplete="off"
              maxlength={200}
              aria-label="Search your library"
              placeholder="Search files, chats, notes, deadlines…"
              class="min-w-0 flex-1 bg-transparent py-1.5 text-[14px] text-fg placeholder:text-subtle focus:outline-none [&::-webkit-search-cancel-button]:hidden"
            />
            <Button type="submit" size="sm">
              Search <Icon name="arrow-right" class="h-3.5 w-3.5" />
            </Button>
          </form>
          <p class="mt-2 text-[11px] text-subtle">
            Or press <kbd class="rounded border border-line bg-surface px-1 font-sans text-[10px]">Ctrl K</kbd> anywhere to search or run a command.
          </p>

          <dl class="mt-5 grid grid-cols-2 gap-2.5 sm:grid-cols-4">
            <div class="rounded-xl border border-line/80 bg-surface/70 px-3 py-2.5 backdrop-blur-sm">
              <dt class="text-[10px] font-medium uppercase tracking-[0.1em] text-subtle">Courses</dt>
              <dd class="mt-0.5 font-display text-lg text-fg">{overview.counts.courses}</dd>
            </div>
            <div class="rounded-xl border border-line/80 bg-surface/70 px-3 py-2.5 backdrop-blur-sm">
              <dt class="text-[10px] font-medium uppercase tracking-[0.1em] text-subtle">Files</dt>
              <dd class="mt-0.5 font-display text-lg text-fg">{overview.counts.sources}</dd>
              <dd class="text-[10px] text-subtle">{overview.counts.indexed_sources} indexed</dd>
            </div>
            <div class="rounded-xl border border-line/80 bg-surface/70 px-3 py-2.5 backdrop-blur-sm">
              <dt class="text-[10px] font-medium uppercase tracking-[0.1em] text-subtle">Study materials</dt>
              <dd class="mt-0.5 font-display text-lg text-fg">{overview.counts.artifacts}</dd>
            </div>
            <div class={`rounded-xl border px-3 py-2.5 backdrop-blur-sm ${dueThisWeek > 0 ? 'border-warning/30 bg-warning-soft/70' : 'border-line/80 bg-surface/70'}`}>
              <dt class={`text-[10px] font-medium uppercase tracking-[0.1em] ${dueThisWeek > 0 ? 'text-warning-text' : 'text-subtle'}`}>Due in 7 days</dt>
              <dd class={`mt-0.5 font-display text-lg ${dueThisWeek > 0 ? 'text-warning-text' : 'text-fg'}`}>{dueThisWeek}</dd>
            </div>
          </dl>
        </div>
      </div>

      <div class="flex flex-col gap-4">
        <section class="flex min-h-0 flex-1 flex-col rounded-2xl border border-line bg-surface p-4 shadow-card sm:p-5">
          <div class="flex items-center justify-between gap-2">
            <h2 class="flex items-center gap-2 text-[13px] font-semibold text-fg">
              <span class="flex h-6 w-6 items-center justify-center rounded-md bg-warning-soft text-warning-text">
                <Icon name="calendar" class="h-3.5 w-3.5" />
              </span>
              Up next
            </h2>
            <span class="text-[11px] text-subtle">Next 14 days</span>
          </div>
          {#if overview.upcoming.length === 0}
            <div class="mt-4 flex flex-1 flex-col justify-center gap-2 rounded-xl border border-dashed border-line px-4 py-5 text-center">
              <p class="text-[13px] font-medium text-fg-soft">Nothing due in the next two weeks</p>
              <p class="text-xs leading-relaxed text-subtle">A little breathing room. Use it to review, or ask what to study next.</p>
              <div class="mt-2 flex flex-wrap justify-center gap-1.5">
                <a href="/search" class="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface px-2.5 py-1.5 text-[11px] font-medium text-fg-soft transition-colors hover:border-accent-line hover:text-fg">
                  <Icon name="search" class="h-3.5 w-3.5" /> Find material to review
                </a>
                <button
                  type="button"
                  onclick={() => dock.ask('What should I study next, and why?')}
                  class="inline-flex items-center gap-1.5 rounded-lg bg-accent-soft px-2.5 py-1.5 text-[11px] font-medium text-accent-text transition-colors hover:bg-accent-soft/75"
                >
                  <Icon name="sparkles" class="h-3.5 w-3.5" /> Ask what to study
                </button>
              </div>
            </div>
          {:else}
            <ul class="mt-3 flex flex-col gap-1">
              {#each overview.upcoming.slice(0, 4) as item (item.assessment_id)}
                <li>
                  <a
                    href={`/courses/${item.course_id}?tab=assessments`}
                    class="group flex items-center gap-3 rounded-lg px-1.5 py-1.5 transition-colors hover:bg-surface-2"
                  >
                    <span class="flex h-9 w-9 shrink-0 flex-col items-center justify-center rounded-lg border border-line bg-surface-2 text-[9px] font-semibold uppercase leading-none text-muted">
                      <span>{new Date(`${item.due_date}T00:00:00Z`).toLocaleDateString('en-US', { month: 'short', timeZone: 'UTC' })}</span>
                      <span class="mt-0.5 text-[13px] font-semibold text-fg">{new Date(`${item.due_date}T00:00:00Z`).getUTCDate()}</span>
                    </span>
                    <span class="min-w-0 flex-1">
                      <span class="block truncate text-[13px] font-medium text-fg group-hover:text-accent-text">{item.title}</span>
                      <span class="block truncate text-[11px] text-subtle">{item.course_name} · {relativeDue(item.due_date, today)}</span>
                    </span>
                    <Icon name="chevron-right" class="h-3.5 w-3.5 shrink-0 text-subtle opacity-0 transition-opacity group-hover:opacity-100" />
                  </a>
                </li>
              {/each}
            </ul>
          {/if}
        </section>

        <form onsubmit={askAssistant} class="rounded-2xl border border-accent-line/60 bg-accent-soft/40 p-4">
          <label for="home-ask" class="flex items-center gap-2 text-[12px] font-semibold text-fg">
            <Icon name="sparkles" class="h-3.5 w-3.5 text-accent-text" />
            Ask your study assistant
          </label>
          <div class="mt-2 flex items-center gap-2 rounded-lg border border-line bg-surface px-2.5 py-1.5 focus-within:border-accent">
            <input
              id="home-ask"
              bind:value={ask}
              maxlength={2000}
              aria-label="Ask your study assistant"
              placeholder="What's due this week? Plan my study time…"
              class="min-w-0 flex-1 bg-transparent py-0.5 text-[13px] text-fg placeholder:text-subtle focus:outline-none"
            />
            <button
              type="submit"
              disabled={!ask.trim()}
              class="flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-accent text-on-accent transition-colors hover:bg-accent-hover disabled:bg-surface-3 disabled:text-subtle"
              aria-label="Ask Stacks"
            >
              <Icon name="arrow-up" class="h-3.5 w-3.5" />
            </button>
          </div>
        </form>
      </div>
    </section>

    <!-- What to study next -->
    {#if queueItems.length > 0}
      <StudyQueue items={queueItems} />
    {/if}

    <!-- Pick up where you left off -->
    {#if recent.length > 0}
      <section>
        <div class="mb-3 flex items-end justify-between gap-3">
          <div>
            <h2 class="font-display text-xl font-medium tracking-tight text-fg">Continue where you left off</h2>
            <p class="mt-0.5 text-[13px] text-muted">Recent chats and study material across every course.</p>
          </div>
          <a href="/search" class="shrink-0 text-[13px] font-medium text-accent-text hover:underline">Search everything</a>
        </div>
        <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {#each recent as item (item.key)}
            <a
              href={item.href}
              class="group flex items-start gap-3 rounded-xl border border-line bg-surface p-3.5 shadow-card transition-all hover:-translate-y-px hover:border-accent-line hover:shadow-lift"
            >
              <span class="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-surface-2 text-muted ring-1 ring-line transition-colors group-hover:bg-accent-soft group-hover:text-accent-text group-hover:ring-accent-line/50">
                <Icon name={item.icon} class="h-4 w-4" />
              </span>
              <span class="min-w-0 flex-1">
                <span class="line-clamp-2 text-[13.5px] font-medium leading-snug text-fg group-hover:text-accent-text">{item.title}</span>
                <span class="mt-1 flex items-center gap-1.5 text-[11px] text-subtle">
                  <span class="truncate">{item.context}</span>
                  <span class="text-line-strong">·</span>
                  <span class="shrink-0">{item.detail}</span>
                </span>
                {#if item.updatedAt}<span class="mt-0.5 block text-[11px] text-subtle">{timeAgo(item.updatedAt)}</span>{/if}
              </span>
              <Icon name="arrow-up-right" class="mt-1 h-3.5 w-3.5 shrink-0 text-subtle opacity-0 transition-opacity group-hover:opacity-100" />
            </a>
          {/each}
        </div>
      </section>
    {/if}

    <!-- My courses -->
    <section>
      <div class="mb-4 flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <h2 class="font-display text-xl font-medium tracking-tight text-fg">My courses</h2>
          <p class="mt-0.5 text-[13px] text-muted">
            {overview.counts.courses === 1 ? 'One course' : `${overview.counts.courses} courses`} · {plural(overview.counts.sources, 'source')} · {plural(overview.counts.artifacts, 'study material')}
          </p>
        </div>
        {#if overview.courses.length > 0}
          <div class="flex flex-wrap items-center gap-2">
            <div class="relative">
              <Icon name="search" class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-subtle" />
              <label for="course-filter" class="sr-only">Filter courses</label>
              <input
                id="course-filter"
                bind:value={courseFilter}
                type="text"
                aria-label="Filter courses"
                placeholder="Filter courses…"
                class="h-9 w-44 rounded-lg border border-line-strong bg-surface pl-8 pr-2.5 text-[13px] text-fg placeholder:text-subtle focus:border-accent focus:outline-none"
              />
            </div>
            <label for="course-sort" class="sr-only">Sort courses</label>
            <select
              id="course-sort"
              bind:value={sortBy}
              class="h-9 rounded-lg border border-line-strong bg-surface px-2.5 text-[13px] text-fg focus:border-accent focus:outline-none"
            >
              <option value="recent">Recently active</option>
              <option value="name">Name</option>
              <option value="due">Next due</option>
            </select>
            <div class="flex items-center rounded-lg border border-line bg-surface p-0.5" role="group" aria-label="Course layout">
              <button
                type="button"
                onclick={() => (view = 'grid')}
                aria-pressed={view === 'grid'}
                aria-label="Grid view"
                class={`flex h-8 w-8 items-center justify-center rounded-md transition-colors ${view === 'grid' ? 'bg-surface-2 text-fg shadow-card' : 'text-subtle hover:text-fg'}`}
              >
                <Icon name="layout-grid" class="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                onclick={() => (view = 'list')}
                aria-pressed={view === 'list'}
                aria-label="List view"
                class={`flex h-8 w-8 items-center justify-center rounded-md transition-colors ${view === 'list' ? 'bg-surface-2 text-fg shadow-card' : 'text-subtle hover:text-fg'}`}
              >
                <Icon name="list" class="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        {/if}
      </div>

      {#if showCreate || overview.courses.length === 0}
        <section class="mb-4 animate-rise rounded-2xl border border-line bg-surface p-5 shadow-card sm:p-6">
          <div class="flex items-start gap-3">
            <span class="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-accent-soft text-accent-text ring-1 ring-accent-line/50">
              <Icon name="graduation-cap" class="h-4 w-4" />
            </span>
            <div>
              <h3 class="text-[15px] font-semibold text-fg">Create a course</h3>
              <p class="mt-0.5 text-sm text-muted">Name it, then add your syllabus, slides, readings, and notes. The tutor answers only from what you add.</p>
            </div>
          </div>
          <form onsubmit={createCourse} class="mt-4 flex flex-col gap-3 sm:flex-row sm:items-end">
            <div class="flex flex-1 flex-col gap-1.5">
              <label for="new-course-name" class="text-[13px] font-medium text-fg-soft">Course name</label>
              <input
                id="new-course-name"
                bind:value={newName}
                required
                maxlength={200}
                placeholder="e.g. CS 161 — Operating Systems"
                class="h-10 rounded-lg border border-line-strong bg-surface px-3 text-sm text-fg shadow-card transition-[border-color,box-shadow] placeholder:text-subtle hover:border-subtle focus:border-accent focus:outline-none focus:ring-3 focus:ring-accent/15"
              />
            </div>
            <Button type="submit" loading={creating} class="h-10">Create course</Button>
          </form>
          {#if createError}<div class="mt-3"><ErrorBanner error={createError} /></div>{/if}
          <div class="mt-4 flex flex-wrap gap-2 border-t border-line pt-4">
            <span class="text-[12px] text-subtle">Have a course export?</span>
            <button type="button" onclick={() => importInput?.click()} class="text-[12px] font-medium text-accent-text hover:underline">
              Import a .course file
            </button>
          </div>
        </section>
      {/if}

      {#if overview.courses.length === 0}
        <EmptyState
          icon="library"
          title="Your library is empty"
          message="Create your first course above, or import a .course file. Your library keeps every source, chat, and study material together on this computer."
        />
      {:else if filteredCourses.length === 0}
        <EmptyState
          icon="search"
          title="No courses match that filter"
          message="Try another word from the course name, or clear the filter to see every course."
        >
          <Button variant="secondary" size="sm" onclick={() => (courseFilter = '')}>Clear filter</Button>
        </EmptyState>
      {:else if view === 'grid'}
        <div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {#each filteredCourses as course (course.course_id)}
            <a
              href={`/courses/${course.course_id}`}
              class="group flex flex-col rounded-2xl border border-line bg-surface p-4 shadow-card transition-all duration-200 hover:-translate-y-0.5 hover:border-line-strong hover:shadow-lift"
            >
              <div class="flex items-start gap-3">
                <Monogram name={course.name} />
                <div class="min-w-0 flex-1">
                  <h3 class="line-clamp-2 font-medium leading-snug text-fg group-hover:text-accent-text">{course.name}</h3>
                  <p class="mt-1 text-[11px] text-subtle">{courseActivity(course)}</p>
                </div>
                <Icon name="arrow-up-right" class="h-4 w-4 shrink-0 text-subtle opacity-0 transition-opacity group-hover:opacity-100" />
              </div>

              {#if course.next_due}
                <div class="mt-3 flex items-center gap-1.5 rounded-lg bg-warning-soft/70 px-2.5 py-1.5 text-[11px] font-medium text-warning-text">
                  <Icon name="calendar" class="h-3.5 w-3.5" />
                  <span class="truncate">Next due {formatDue(course.next_due)} · {relativeDue(course.next_due, today)}</span>
                </div>
              {:else}
                <div class="mt-3 flex items-center gap-1.5 rounded-lg bg-surface-2/70 px-2.5 py-1.5 text-[11px] text-subtle">
                  <Icon name="calendar" class="h-3.5 w-3.5" />
                  No upcoming deadline
                </div>
              {/if}

              <div class="mt-auto grid grid-cols-3 gap-2 pt-4 text-[11px] text-subtle">
                <span class="inline-flex items-center gap-1.5" title={plural(course.source_count, 'file')}>
                  <Icon name="file-text" class="h-3.5 w-3.5 text-subtle" />
                  {course.source_count}
                </span>
                <span class="inline-flex items-center gap-1.5" title={plural(course.chat_count, 'chat')}>
                  <Icon name="message-square" class="h-3.5 w-3.5 text-subtle" />
                  {course.chat_count}
                </span>
                <span class="inline-flex items-center gap-1.5" title={plural(course.artifact_count, 'study material')}>
                  <Icon name="package" class="h-3.5 w-3.5 text-subtle" />
                  {course.artifact_count}
                </span>
              </div>
              {#if course.source_count > 0 && course.indexed_source_count < course.source_count}
                <div class="mt-2.5">
                  <div class="h-1 overflow-hidden rounded-full bg-surface-3">
                    <div class="h-full rounded-full bg-accent" style:width={`${(course.indexed_source_count / course.source_count) * 100}%`}></div>
                  </div>
                  <p class="mt-1 text-[10px] text-subtle">{course.indexed_source_count} of {course.source_count} files indexed</p>
                </div>
              {/if}
            </a>
          {/each}
        </div>
      {:else}
        <div class="overflow-hidden rounded-2xl border border-line bg-surface shadow-card">
          <ul class="divide-y divide-line">
            {#each filteredCourses as course (course.course_id)}
              <li>
                <a
                  href={`/courses/${course.course_id}`}
                  class="group flex flex-wrap items-center gap-3 px-4 py-3 transition-colors hover:bg-surface-2 sm:px-5"
                >
                  <Monogram name={course.name} size="sm" />
                  <span class="min-w-0 flex-1">
                    <span class="block truncate text-[14px] font-medium text-fg group-hover:text-accent-text">{course.name}</span>
                    <span class="block text-[11px] text-subtle">
                      {courseActivity(course)} · {plural(course.source_count, 'file')} · {plural(course.chat_count, 'chat')} · {plural(course.artifact_count, 'study material')}
                    </span>
                  </span>
                  {#if course.next_due}
                    <span class="rounded-full bg-warning-soft px-2.5 py-1 text-[11px] font-medium text-warning-text">
                      Due {relativeDue(course.next_due, today)}
                    </span>
                  {/if}
                  <Icon name="chevron-right" class="h-4 w-4 shrink-0 text-subtle" />
                </a>
              </li>
            {/each}
          </ul>
        </div>
      {/if}
    </section>
  </div>
{/if}

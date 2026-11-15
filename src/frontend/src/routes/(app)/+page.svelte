<script lang="ts">
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { api } from '$lib/api/client';
  import type { paths } from '$lib/api/schema';
  import Button from '$lib/components/Button.svelte';
  import EmptyState from '$lib/components/EmptyState.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Monogram from '$lib/components/Monogram.svelte';
  import PageHeader from '$lib/components/PageHeader.svelte';
  import Skeleton from '$lib/components/Skeleton.svelte';
  import TextInput from '$lib/components/TextInput.svelte';
  import { formatBytes } from '$lib/utils/format';
  import { plural } from '$lib/utils/labels';

  type CourseView =
    paths['/courses']['get']['responses'][200]['content']['application/json'][number];

  let courses = $state<CourseView[]>([]);
  let loading = $state(true);
  let error = $state<unknown>(null);
  let newName = $state('');
  let creating = $state(false);
  let createError = $state<unknown>(null);
  let showCreate = $state(false);
  let importing = $state(false);
  let importInput = $state<HTMLInputElement | null>(null);
  let ask = $state('');

  function askAssistant(event: SubmitEvent) {
    event.preventDefault();
    const text = ask.trim();
    if (text) void goto(`/assistant?ask=${encodeURIComponent(text.slice(0, 2000))}`);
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

  onMount(() => {
    load().catch((err) => {
      error = err;
      loading = false;
    });
  });

  async function load() {
    loading = true;
    error = null;
    try {
      const { data, error: err } = await api.GET('/courses');
      if (err || !data) throw err ?? new Error('unexpected empty response');
      courses = data;
    } finally {
      loading = false;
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
</script>

{#snippet courseCard(course: CourseView)}
  <a
    href={`/courses/${course.course_id}`}
    class="group flex flex-col rounded-2xl border border-line bg-surface p-5 shadow-card transition-all duration-200 hover:-translate-y-0.5 hover:border-line-strong hover:shadow-lift"
  >
    <Monogram name={course.name} />
    <p class="mt-4 line-clamp-2 font-medium leading-snug text-fg">{course.name}</p>
    <div class="mt-auto flex items-center gap-3 pt-3 text-xs text-muted">
      <span class="inline-flex items-center gap-1">
        <Icon name="file-text" class="h-3.5 w-3.5 text-subtle" />
        {plural(course.source_count, 'source')}
      </span>
      <span class="inline-flex items-center gap-1">
        <Icon name="hard-drive" class="h-3.5 w-3.5 text-subtle" />
        {formatBytes(course.stored_bytes ?? 0)}
      </span>
      <Icon
        name="arrow-right"
        class="ml-auto h-4 w-4 -translate-x-1 text-subtle opacity-0 transition-all group-hover:translate-x-0 group-hover:text-accent-text group-hover:opacity-100"
      />
    </div>
  </a>
{/snippet}

<PageHeader
  title="My courses"
  description="Your source-grounded courses, saved work, and course memory live here on this computer."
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
      {#if courses.length > 0}
        <Button onclick={() => (showCreate = !showCreate)} variant={showCreate ? 'secondary' : 'primary'}>
          <Icon name={showCreate ? 'x' : 'plus'} class="h-4 w-4" />
          {showCreate ? 'Cancel' : 'New course'}
        </Button>
      {/if}
    {/if}
  {/snippet}
</PageHeader>

{#if error}
  <ErrorBanner {error} />
{:else if loading}
  <div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
    {#each [0, 1, 2] as i (i)}<Skeleton class="h-40 rounded-2xl" />{/each}
  </div>
{:else}
  <div class="flex flex-col gap-10">
    {#if courses.length > 0}
      <form
        onsubmit={askAssistant}
        class="flex flex-col gap-3 rounded-2xl border border-accent-line/60 bg-accent-soft/40 p-4 sm:flex-row sm:items-center sm:p-5"
      >
        <span class="hidden h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-accent text-on-accent shadow-card sm:flex">
          <Icon name="sparkles" class="h-5 w-5" />
        </span>
        <div class="min-w-0 flex-1">
          <label for="home-ask" class="text-[13px] font-semibold text-fg">Ask your study assistant</label>
          <input
            id="home-ask"
            bind:value={ask}
            maxlength={2000}
            placeholder="What's due this week? Plan my study time. Quiz me on…"
            class="mt-1.5 w-full rounded-lg border border-line bg-surface px-3 py-2 text-[14px] text-fg placeholder:text-subtle focus:border-accent focus:outline-none"
          />
        </div>
        <Button type="submit" disabled={!ask.trim()}>
          Ask <Icon name="arrow-right" class="h-4 w-4" />
        </Button>
      </form>
    {/if}

    {#if courses.length === 0 || showCreate}
      <section class="animate-rise rounded-2xl border border-line bg-surface p-5 shadow-card sm:p-6">
        <h2 class="text-[15px] font-semibold text-fg">Create a course</h2>
        <p class="mt-1 text-sm text-muted">
          Give it a name, then upload your syllabus, slides, and notes.
        </p>
        <form onsubmit={createCourse} class="mt-5 flex flex-col gap-3 sm:flex-row sm:items-end">
          <div class="flex-1">
            <TextInput
              label="Course name"
              bind:value={newName}
              required
              maxlength={200}
              placeholder="e.g. CS 161 — Operating Systems"
            />
          </div>
          <Button type="submit" loading={creating} class="h-10">Create course</Button>
        </form>
        {#if createError}<div class="mt-4"><ErrorBanner error={createError} /></div>{/if}
      </section>
    {/if}

    {#if courses.length === 0}
      <EmptyState
        icon="book"
        title="No courses yet"
        message="Create a course above, upload your materials, and the tutor will answer from them."
      />
    {:else}
      <div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {#each courses as course (course.course_id)}{@render courseCard(course)}{/each}
      </div>
    {/if}
  </div>
{/if}

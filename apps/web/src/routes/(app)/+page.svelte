<script lang="ts">
  import { onMount } from 'svelte';
  import Button from '@stacks/ui/Button.svelte';
  import EmptyState from '@stacks/ui/EmptyState.svelte';
  import Monogram from '@stacks/ui/Monogram.svelte';
  import PageHeader from '@stacks/ui/PageHeader.svelte';
  import Skeleton from '@stacks/ui/Skeleton.svelte';
  import TextInput from '@stacks/ui/TextInput.svelte';
  import { formatBytes, timeAgo } from '@stacks/ui/format';
  import { plural } from '@stacks/ui/labels';
  import { api, type Schemas } from '$lib/api';
  import ProblemNotice from '$lib/components/ProblemNotice.svelte';
  import { problemFrom, type Problem } from '$lib/errors';

  let courses = $state<Schemas['CourseView'][] | null>(null);
  let problem = $state<Problem | null>(null);
  let name = $state('');
  let creating = $state(false);

  async function load() {
    try {
      const { data } = await api.GET('/courses');
      courses = data ?? [];
    } catch (err) {
      problem = problemFrom(err);
      courses = [];
    }
  }

  async function create(event: SubmitEvent) {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed || creating) return;
    creating = true;
    problem = null;
    try {
      const { data } = await api.POST('/courses', { body: { name: trimmed } });
      if (data) courses = [data, ...(courses ?? [])];
      name = '';
    } catch (err) {
      problem = problemFrom(err);
    } finally {
      creating = false;
    }
  }

  onMount(load);
</script>

<svelte:head><title>Courses · Stacks</title></svelte:head>

<PageHeader title="Your courses" description="Each course keeps its own files, chats and study plan." />

<form class="mt-6 flex max-w-xl items-end gap-2" onsubmit={create}>
  <div class="flex-1">
    <TextInput label="New course" placeholder="e.g. BIOL 201 – Cell Biology" maxlength={120} bind:value={name} />
  </div>
  <Button type="submit" loading={creating} disabled={!name.trim()}>Create</Button>
</form>

{#if problem}<div class="mt-4 max-w-xl"><ProblemNotice {problem} /></div>{/if}

<section class="mt-8" aria-label="Courses">
  {#if courses === null}
    <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
      {#each [0, 1, 2] as i (i)}<Skeleton class="h-24 rounded-xl" />{/each}
    </div>
  {:else if courses.length === 0}
    <EmptyState title="No courses yet" message="Create one above, then add your syllabus, slides and readings." icon="graduation-cap" />
  {:else}
    <ul class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
      {#each courses as course (course.course_id)}
        <li>
          <a
            href={`/courses/${course.course_id}`}
            class="flex h-full items-start gap-3 rounded-xl border border-line bg-surface p-4 transition hover:border-line-strong hover:shadow-sm"
          >
            <Monogram name={course.name} />
            <div class="min-w-0">
              <p class="truncate font-medium text-fg">{course.name}</p>
              <p class="mt-1 text-xs text-muted">
                {plural(course.source_count, 'file')} · {formatBytes(course.stored_bytes)} · created {timeAgo(course.created_at)}
              </p>
            </div>
          </a>
        </li>
      {/each}
    </ul>
  {/if}
</section>

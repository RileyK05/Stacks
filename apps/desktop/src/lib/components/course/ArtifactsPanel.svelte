<script lang="ts">
  import { api } from '$lib/api/client';
  import { goto } from '$app/navigation';
  import Button from '$lib/components/Button.svelte';
  import EmptyState from '$lib/components/EmptyState.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Skeleton from '$lib/components/Skeleton.svelte';
  import {
    KIND_ICONS,
    KIND_LABELS,
    createArtifact,
    renameArtifact,
    type ArtifactKind,
    type ArtifactSummary
  } from '$lib/stores/artifact.svelte';
  import { timeAgo } from '$lib/utils/format';
  import { confirmDialog } from '$lib/stores/confirm.svelte';
  import { toast } from '$lib/stores/toast.svelte';

  interface Props {
    courseId: string;
    artifacts: ArtifactSummary[];
    loading: boolean;
    onchanged: () => Promise<void>;
    /** Open an artifact in the side panel instead of navigating. */
    onopen?: (summary: ArtifactSummary) => void;
  }

  let { courseId, artifacts, loading, onchanged, onopen }: Props = $props();

  let creating = $state<ArtifactKind | null>(null);
  let error = $state<unknown>(null);
  let examOpen = $state(false);
  let examFile = $state<File | null>(null);
  let generating = $state(false);
  let renaming = $state<string | null>(null);
  let newTitle = $state('');
  let filter = $state('');
  let kindFilter = $state<'all' | ArtifactKind>('all');
  let sortBy = $state<'recent' | 'title'>('recent');

  const filteredArtifacts = $derived.by(() => {
    const term = filter.trim().toLowerCase();
    const list = artifacts.filter((artifact) => {
      if (kindFilter !== 'all' && artifact.kind !== kindFilter) return false;
      return !term || artifact.title.toLowerCase().includes(term);
    });
    return [...list].sort((a, b) => {
      if (sortBy === 'title') return a.title.localeCompare(b.title, undefined, { sensitivity: 'base' });
      return Date.parse(b.updated_at) - Date.parse(a.updated_at);
    });
  });

  const availableKinds = $derived(
    [...new Set(artifacts.map((artifact) => artifact.kind))].sort((a, b) =>
      KIND_LABELS[a].localeCompare(KIND_LABELS[b])
    )
  );

  const newKinds: { kind: ArtifactKind; hint: string }[] = [
    { kind: 'doc', hint: 'Course notes, study guides, summaries' },
    { kind: 'sheet', hint: 'Schedules and trackers for your work' },
    { kind: 'slides', hint: 'A study deck to review and present' },
    { kind: 'quiz', hint: 'Practice questions' },
    { kind: 'flashcards', hint: 'Terms to memorise' },
    { kind: 'mind_map', hint: 'Explore cited topics and their connections' }
  ];

  function focusOnMount(node: HTMLInputElement) {
    node.focus();
    node.select();
  }

  async function create(kind: ArtifactKind) {
    if (creating !== null) return;
    creating = kind;
    error = null;
    try {
      const created = await createArtifact(courseId, kind);
      await goto(`/courses/${courseId}/artifacts/${created.artifact_id}`);
    } catch (caught) {
      error = caught;
    } finally {
      creating = null;
    }
  }

  async function rename(artifactId: string) {
    const title = newTitle.trim();
    if (!title) return;
    error = null;
    try {
      const { data: current, error: loadError } = await api.GET('/courses/{course_id}/artifacts/{artifact_id}', {
        params: { path: { course_id: courseId, artifact_id: artifactId } }
      });
      if (loadError || !current) throw loadError ?? new Error('Artifact unavailable');
      if (title !== current.title) {
        await renameArtifact(courseId, artifactId, title, current.version);
        await onchanged();
      }
      renaming = null;
    } catch (caught) { error = caught; }
  }

  async function generateExam(event: SubmitEvent) {
    event.preventDefault();
    if (!examFile || generating || creating !== null) return;
    generating = true;
    error = null;
    try {
      const form = new FormData();
      form.append('file', examFile);
      const { data } = await api.POST('/courses/{course_id}/artifacts/exam-style', {
        params: { path: { course_id: courseId } },
        body: form as never
      });
      if (!data) throw new Error('Could not generate practice questions.');
      await onchanged();
      await goto(`/courses/${courseId}/artifacts/${data.artifact_id}`);
    } catch (caught) {
      error = caught;
    } finally {
      generating = false;
    }
  }

  async function remove(artifactId: string, title: string) {
    if (!(await confirmDialog({ title: 'Delete this artifact?', message: `Delete “${title}” and its version history from this course?`, confirmLabel: 'Delete', danger: true }))) return;
    error = null;
    try {
      const { error: deleteError } = await api.DELETE('/courses/{course_id}/artifacts/{artifact_id}', {
        params: { path: { course_id: courseId, artifact_id: artifactId } }
      });
      if (deleteError) throw deleteError;
      await onchanged();
      toast('Artifact deleted.');
    } catch (caught) { error = caught; }
  }
</script>

<div class="flex flex-col gap-6">
  <section>
    <p class="mb-2.5 text-[13px] font-medium text-fg-soft">Create</p>
    <div class="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
      {#each newKinds as item (item.kind)}
        <button
          type="button"
          onclick={() => create(item.kind)}
          disabled={creating !== null}
          class="group flex flex-col items-start gap-2 rounded-xl border border-line bg-surface p-3.5 text-left shadow-card transition-all hover:-translate-y-px hover:border-accent-line hover:shadow-lift disabled:opacity-60"
        >
          <span class="flex h-8 w-8 items-center justify-center rounded-lg bg-accent-soft text-accent-text">
            <Icon name={KIND_ICONS[item.kind]} class="h-4 w-4" />
          </span>
          <span class="text-sm font-semibold text-fg">{creating === item.kind ? 'Creating…' : `New ${KIND_LABELS[item.kind].toLowerCase()}`}</span>
          <span class="text-xs text-subtle">{item.hint}</span>
        </button>
      {/each}
      <button
        type="button"
        onclick={() => (examOpen = !examOpen)}
        aria-expanded={examOpen}
        disabled={creating !== null || generating}
        class="group flex flex-col items-start gap-2 rounded-xl border border-line bg-surface p-3.5 text-left shadow-card transition-all hover:-translate-y-px hover:border-accent-line hover:shadow-lift disabled:opacity-60"
      >
        <span class="flex h-8 w-8 items-center justify-center rounded-lg bg-accent-soft text-accent-text">
          <Icon name="target" class="h-4 w-4" />
        </span>
        <span class="text-sm font-semibold text-fg">Exam-style practice</span>
        <span class="text-xs text-subtle">Upload a quiz or exam and practice new questions in that style</span>
      </button>
    </div>
    {#if examOpen}
      <form onsubmit={generateExam} class="mt-3 flex flex-col gap-3 rounded-xl border border-line bg-surface p-4 shadow-card">
        <p class="text-sm leading-relaxed text-muted">
          Upload a PDF or photo of a quiz or exam. Stacks reads it for topics, difficulty, and question formats, then writes new questions from your course materials. The file is not added to your sources, and the original questions are not answered.
        </p>
        <input
          type="file"
          accept=".pdf,.png,.jpg,.jpeg,.webp,application/pdf,image/png,image/jpeg,image/webp"
          aria-label="Quiz or exam file"
          onchange={(event) => (examFile = event.currentTarget.files?.[0] ?? null)}
          class="text-sm text-fg file:mr-3 file:rounded-lg file:border-0 file:bg-accent-soft file:px-3 file:py-1.5 file:text-sm file:font-medium file:text-accent-text"
        />
        <div class="flex items-center gap-2">
          <Button type="submit" size="sm" loading={generating} disabled={!examFile}>Generate practice</Button>
          <Button type="button" variant="ghost" size="sm" onclick={() => (examOpen = false)} disabled={generating}>Cancel</Button>
        </div>
      </form>
    {/if}
    {#if error}<div class="mt-3"><ErrorBanner {error} /></div>{/if}
  </section>

  <section>
    <div class="mb-3 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
      <div>
        <p class="text-[13px] font-medium text-fg-soft">In this course</p>
        {#if artifacts.length > 0}
          <p class="mt-0.5 text-[11px] text-subtle">{filteredArtifacts.length} of {artifacts.length} shown</p>
        {/if}
      </div>
      {#if artifacts.length > 0}
        <div class="flex flex-wrap items-center gap-2">
          <div class="relative">
            <Icon name="search" class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-subtle" />
            <label for="artifact-filter" class="sr-only">Find a study material</label>
            <input
              id="artifact-filter"
              bind:value={filter}
              type="text"
              aria-label="Find study material"
              placeholder="Find study material…"
              class="h-8 w-44 rounded-lg border border-line bg-surface pl-8 pr-2.5 text-[12px] text-fg placeholder:text-subtle focus:border-accent focus:outline-none"
            />
          </div>
          <label for="artifact-kind" class="sr-only">Filter by kind</label>
          <select
            id="artifact-kind"
            bind:value={kindFilter}
            class="h-8 rounded-lg border border-line bg-surface px-2 text-[12px] text-fg focus:border-accent focus:outline-none"
          >
            <option value="all">All kinds</option>
            {#each availableKinds as kind (kind)}
              <option value={kind}>{KIND_LABELS[kind]}</option>
            {/each}
          </select>
          <label for="artifact-sort" class="sr-only">Sort study material</label>
          <select
            id="artifact-sort"
            bind:value={sortBy}
            class="h-8 rounded-lg border border-line bg-surface px-2 text-[12px] text-fg focus:border-accent focus:outline-none"
          >
            <option value="recent">Recently edited</option>
            <option value="title">Title</option>
          </select>
        </div>
      {/if}
    </div>
    {#if loading}
      <div class="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {#each [0, 1, 2] as row (row)}<Skeleton class="h-28 rounded-2xl" />{/each}
      </div>
    {:else if artifacts.length === 0}
      <EmptyState
        icon="package"
        title="No artifacts yet"
        message="Create one above, or save a quiz, table or study guide from a chat. Everything you make stays in this course, with its sources."
      />
    {:else if filteredArtifacts.length === 0}
      <div class="rounded-2xl border border-dashed border-line-strong px-6 py-8 text-center">
        <p class="text-sm text-muted">No study material matches that filter.</p>
        <button
          type="button"
          onclick={() => {
            filter = '';
            kindFilter = 'all';
          }}
          class="mt-2 text-[12px] font-medium text-accent-text hover:underline"
        >
          Show everything
        </button>
      </div>
    {:else}
      <div class="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {#each filteredArtifacts as artifact (artifact.artifact_id)}
          <div class="group flex flex-col gap-3 rounded-2xl border border-line bg-surface p-4 shadow-card transition-all hover:border-accent-line hover:shadow-lift">
            <div class="flex items-center gap-2.5">
              <span class="flex h-9 w-9 items-center justify-center rounded-xl bg-accent-soft text-accent-text ring-1 ring-accent-line/40">
                <Icon name={KIND_ICONS[artifact.kind]} class="h-[18px] w-[18px]" />
              </span>
              <span class="text-xs font-medium uppercase tracking-wide text-subtle">{KIND_LABELS[artifact.kind]}</span>
              {#if artifact.origin?.by === 'chat'}
                <span class="ml-auto rounded-md bg-surface-2 px-1.5 py-0.5 text-[11px] text-muted">from a chat</span>
              {/if}
            </div>
            {#if renaming === artifact.artifact_id}
              <form onsubmit={(event) => { event.preventDefault(); void rename(artifact.artifact_id); }} class="flex gap-2">
                <input
                  aria-label="Artifact title"
                  bind:value={newTitle}
                  maxlength="200"
                  use:focusOnMount
                  onkeydown={(e) => e.key === 'Escape' && (renaming = null)}
                  class="min-w-0 flex-1 rounded-lg border border-line bg-surface-2 px-2 py-1 text-sm text-fg"
                />
                <button type="submit" class="text-xs font-medium text-accent-text">Save</button>
                <button type="button" onclick={() => (renaming = null)} class="text-xs text-muted hover:text-fg">Cancel</button>
              </form>
            {:else}
              <button
                type="button"
                onclick={() => (onopen ? onopen(artifact) : goto(`/courses/${courseId}/artifacts/${artifact.artifact_id}`))}
                class="line-clamp-2 text-left font-display text-lg font-medium leading-snug tracking-tight text-fg hover:text-accent-text"
              >
                {artifact.title}
              </button>
            {/if}
            <p class="mt-auto text-xs text-subtle">Edited {timeAgo(artifact.updated_at)} · v{artifact.version}</p>
            <div class="flex gap-3 border-t border-line pt-2 text-xs">
              <button type="button" onclick={() => { renaming = artifact.artifact_id; newTitle = artifact.title; }} class="text-muted hover:text-fg">Rename</button>
              <button type="button" onclick={() => remove(artifact.artifact_id, artifact.title)} class="text-muted hover:text-danger-text">Delete</button>
            </div>
          </div>
        {/each}
      </div>
    {/if}
  </section>
</div>

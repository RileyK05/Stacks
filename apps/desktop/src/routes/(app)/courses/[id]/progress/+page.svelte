<script lang="ts">
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { api } from '$lib/api/client';
  import type { components } from '$lib/api/schema';
  import Button from '$lib/components/Button.svelte';
  import EmptyState from '$lib/components/EmptyState.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import StudyQueue from '$lib/components/StudyQueue.svelte';

  type Course = components['schemas']['CourseView'];
  type Learning = components['schemas']['LearningView'];
  type QueueView = components['schemas']['StudyQueue'];
  type Target = Learning['targets'][number];

  const courseId = page.params.id ?? '';
  let course = $state<Course | null>(null);
  let learning = $state<Learning | null>(null);
  let queue = $state<QueueView | null>(null);
  let loading = $state(true);
  let error = $state<unknown>(null);

  const targets = $derived(learning?.targets ?? []);
  const calibration = $derived(learning?.calibration ?? []);
  const patterns = $derived(learning?.misconceptions ?? []);
  const queueItems = $derived(queue?.items ?? []);
  const grouped = $derived.by(() => {
    const groups = new Map<string, Target[]>();
    for (const target of targets) {
      const list = groups.get(target.topic) ?? [];
      list.push(target);
      groups.set(target.topic, list);
    }
    return [...groups.entries()].map(([topic, items]) => ({
      topic,
      items: [...items].sort((a, b) => a.capability.localeCompare(b.capability))
    }));
  });

  function capTone(value: number | null): string {
    if (value === null) return 'bg-surface-3 text-muted';
    if (value < 60) return 'bg-danger-soft text-danger-text';
    if (value < 80) return 'bg-warning-soft text-warning-text';
    return 'bg-success-soft text-success-text';
  }

  function capLabel(value: number | null): string {
    if (value === null) return 'Unknown';
    if (value < 60) return 'Needs review';
    if (value < 80) return 'Developing';
    return 'Strong';
  }

  onMount(() => {
    async function load() {
      loading = true;
      error = null;
      try {
        const [courseResult, learningResult, queueResult] = await Promise.all([
          api.GET('/courses/{course_id}', { params: { path: { course_id: courseId } } }),
          api.GET('/courses/{course_id}/learning', {
            params: { path: { course_id: courseId } }
          }),
          api.GET('/courses/{course_id}/study-queue', {
            params: { path: { course_id: courseId }, query: { limit: 8 } }
          })
        ]);
        if (courseResult.error || !courseResult.data) {
          throw courseResult.error ?? new Error('Course not found.');
        }
        course = courseResult.data;
        if (learningResult.error) throw learningResult.error;
        learning = learningResult.data ?? null;
        queue = queueResult.data ?? null;
      } catch (caught) {
        error = caught;
      } finally {
        loading = false;
      }
    }
    void load();
  });
</script>

<svelte:head><title>Progress · Stacks</title></svelte:head>

<div class="mx-auto flex w-full max-w-5xl flex-col gap-7 px-5 py-6">
  <a
    href={`/courses/${courseId}`}
    class="inline-flex items-center gap-1 self-start text-sm font-medium text-muted transition-colors hover:text-fg"
  >
    <Icon name="chevron-left" class="h-4 w-4" /> Back to course
  </a>

  <header class="flex flex-wrap items-start justify-between gap-4">
    <div>
      <p class="text-[11px] font-semibold uppercase tracking-[0.14em] text-accent-text">Progress</p>
      <h1 class="mt-1 font-display text-2xl text-fg">{course?.name ?? 'Course progress'}</h1>
      <p class="mt-1 max-w-2xl text-sm leading-relaxed text-muted">
        What Stacks has measured, what it has not, and the next useful action.
        Scores are evidence estimates; confidence explains which misses matter most.
      </p>
    </div>
    <div class="flex flex-wrap gap-2">
      <Button variant="secondary" onclick={() => void goto(`/courses/${courseId}/probe`)}>
        <Icon name="target" class="h-4 w-4" /> Cold probe
      </Button>
      <Button variant="ghost" onclick={() => void goto(`/courses/${courseId}?tab=memory`)}>
        <Icon name="bookmark" class="h-4 w-4" /> Memory
      </Button>
    </div>
  </header>

  {#if error}<ErrorBanner {error} />{/if}

  {#if loading}
    <p class="text-sm text-muted">Building your progress view…</p>
  {:else}
    {#if queueItems.length > 0}
      <StudyQueue
        items={queueItems}
        title="What to study next"
        subtitle="Ranked from this course's deadlines, weak or unmeasured topics, missing readings, and open checks."
        showCourse={false}
      />
    {:else}
      <EmptyState
        icon="target"
        title="Nothing to recommend yet"
        message="Start a cold probe or practice a quiz; the queue builds itself from what Stacks learns."
      >
        <Button onclick={() => void goto(`/courses/${courseId}/probe`)}>Start a cold probe</Button>
      </EmptyState>
    {/if}

    <section class="rounded-2xl border border-line bg-surface p-4 shadow-card sm:p-5">
      <div class="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h2 class="font-display text-xl text-fg">Capability matrix</h2>
          <p class="mt-0.5 text-[13px] text-muted">
            Five capabilities per topic. Unknown means no independent evidence yet; a score is capped until enough independent questions support it.
          </p>
        </div>
        <span class="text-[11px] text-subtle">{targets.length} measured or pending</span>
      </div>
      {#if grouped.length === 0}
        <p class="mt-4 rounded-xl border border-dashed border-line p-4 text-sm text-muted">
          No topics yet. Add course material and practice once; capabilities appear here.
        </p>
      {:else}
        <div class="mt-4 grid gap-3 md:grid-cols-2">
          {#each grouped as group (group.topic)}
            <div class="rounded-xl border border-line bg-surface-2/50 p-3">
              <h3 class="text-sm font-semibold text-fg">{group.topic}</h3>
              <ul class="mt-2 flex flex-col gap-1.5">
                {#each group.items as target (target.capability)}
                  <li class="flex items-center justify-between gap-2 text-xs">
                    <span class="capitalize text-fg-soft">{target.capability.replaceAll('_', ' ')}</span>
                    <span class={`rounded-full px-2 py-0.5 font-semibold ${capTone(target.proficiency)}`}>
                      {target.proficiency === null ? 'Unknown' : `${target.proficiency}/100 · ${capLabel(target.proficiency)}`}
                    </span>
                  </li>
                {/each}
              </ul>
            </div>
          {/each}
        </div>
      {/if}
    </section>

    {#if patterns.length}
      <section class="rounded-2xl border border-line bg-surface p-4 shadow-card sm:p-5">
        <h2 class="font-display text-xl text-fg">Recurring patterns</h2>
        <p class="mt-0.5 text-[13px] text-muted">Why answers missed, in a small source-linked vocabulary. These labels are diagnostic and never change a score.</p>
        <ul class="mt-4 grid gap-2 md:grid-cols-2">
          {#each patterns.slice(0, 8) as pattern}
            <li class="rounded-xl border border-line bg-surface-2/50 p-3">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <span class="text-sm font-semibold text-fg">{pattern.label}</span>
                <span class="rounded-full bg-warning-soft px-2 py-0.5 text-[11px] font-semibold text-warning-text">{pattern.count}×</span>
              </div>
              <p class="mt-1 text-xs capitalize text-subtle">{pattern.topic} · {pattern.capability}</p>
              {#if pattern.example}<p class="mt-1 text-xs text-muted">{pattern.example}</p>{/if}
            </li>
          {/each}
        </ul>
      </section>
    {/if}

    <section class="rounded-2xl border border-line bg-surface p-4 shadow-card sm:p-5">
      <h2 class="font-display text-xl text-fg">Confidence and outcomes</h2>
      <p class="mt-0.5 text-[13px] text-muted">
        Fresh, independent answers only. A confident miss is a wrong model the student trusts, so it leads the queue. Confidence never changes the score.
      </p>
      {#if calibration.length === 0}
        <p class="mt-4 rounded-xl border border-dashed border-line p-4 text-sm text-muted">
          Answer the confidence prompt before submitting a quiz or probe to build this view.
        </p>
      {:else}
        <div class="mt-4 grid gap-2 md:grid-cols-2">
          {#each calibration as cell (cell.topic + cell.capability)}
            <div class={`rounded-xl border p-3 ${cell.confident_wrong > 0 ? 'border-warning/40 bg-warning-soft/40' : 'border-line bg-surface-2/50'}`}>
              <div class="flex flex-wrap items-center justify-between gap-2">
                <h3 class="text-sm font-semibold text-fg">{cell.topic} · <span class="capitalize">{cell.capability}</span></h3>
                {#if cell.confident_wrong > 0}
                  <span class="rounded-full bg-warning-soft px-2 py-0.5 text-[11px] font-semibold text-warning-text">
                    {cell.confident_wrong} confident miss{cell.confident_wrong === 1 ? '' : 'es'}
                  </span>
                {/if}
              </div>
              <dl class="mt-2 grid grid-cols-3 gap-2 text-center text-xs">
                <div class="rounded-lg bg-surface px-1 py-1.5">
                  <dt class="text-subtle">Confident</dt>
                  <dd class="font-semibold text-fg">{cell.confident_correct} / {cell.confident_wrong}</dd>
                </div>
                <div class="rounded-lg bg-surface px-1 py-1.5">
                  <dt class="text-subtle">Unsure</dt>
                  <dd class="font-semibold text-fg">{cell.unsure_correct} / {cell.unsure_wrong}</dd>
                </div>
                <div class="rounded-lg bg-surface px-1 py-1.5">
                  <dt class="text-subtle">Guessing</dt>
                  <dd class="font-semibold text-fg">{cell.guess_correct} / {cell.guess_wrong}</dd>
                </div>
              </dl>
              <p class="mt-1.5 text-[11px] text-subtle">Right / wrong{cell.unrated ? ` · ${cell.unrated} unrated` : ''}</p>
            </div>
          {/each}
        </div>
      {/if}
    </section>
  {/if}
</div>

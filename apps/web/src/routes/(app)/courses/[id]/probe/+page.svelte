<script lang="ts">
  import { onMount } from 'svelte';
  import { page } from '$app/state';
  import { api } from '$lib/api/client';
  import type { components } from '$lib/api/schema';
  import Button from '@stacks/ui/Button.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '@stacks/ui/Icon.svelte';
  import Quiz from '$lib/components/Quiz.svelte';
  import { PracticeSession } from '$lib/stores/practice.svelte';

  type ProbeState = components['schemas']['ProbeState'];
  const courseId = page.params.id ?? '';
  let probeState = $state<ProbeState | null>(null);
  let session = $state<PracticeSession | null>(null);
  let loading = $state(true);
  let starting = $state(false);
  let error = $state<unknown>(null);

  const completed = $derived(probeState?.probe.status === 'completed');
  const targets = $derived(probeState?.probe.targets ?? []);
  const confidenceComplete = $derived.by(() => {
    const active = session;
    if (!active || active.questions.length === 0) return false;
    return active.questions.every((_, index) => active.confidence[index] != null);
  });

  function openProbe(next: ProbeState) {
    probeState = next;
    session = new PracticeSession(next.suite.questions, next.suite.suite_id);
    void session.connect(courseId);
  }

  onMount(() => {
    async function load() {
      loading = true;
      error = null;
      try {
        const { data } = await api.GET('/courses/{course_id}/probes/latest', {
          params: { path: { course_id: courseId } }
        });
        if (data) openProbe(data);
      } catch (caught) {
        // The client throws on every failed request; "no probe yet" is the
        // ordinary first visit, not an error.
        if ((caught as { status?: number }).status !== 404) error = caught;
      } finally {
        loading = false;
      }
    }
    void load();
  });

  async function start() {
    if (starting) return;
    starting = true;
    error = null;
    try {
      const { data, error: err } = await api.POST('/courses/{course_id}/probes', {
        params: { path: { course_id: courseId } }
      });
      if (err || !data) throw err ?? new Error('The probe could not be built.');
      openProbe(data);
    } catch (caught) {
      error = caught;
    } finally {
      starting = false;
    }
  }
</script>

<svelte:head><title>Cold probe · Stacks</title></svelte:head>

<div class="mx-auto flex w-full max-w-4xl flex-col gap-5 px-5 py-6">
  <a
    href={`/courses/${courseId}`}
    class="inline-flex items-center gap-1 self-start text-sm font-medium text-muted transition-colors hover:text-fg"
  >
    <Icon name="chevron-left" class="h-4 w-4" /> Back to course
  </a>

  <header class="flex flex-col gap-2">
    <p class="text-[11px] font-semibold uppercase tracking-[0.14em] text-accent-text">Cold probe</p>
    <h1 class="font-display text-2xl text-fg">What do you know before you study?</h1>
    <p class="max-w-2xl text-sm leading-relaxed text-muted">
      A short quiz drawn from topics you have not checked yet, your weakest topics, and
      anything that has gone stale. Hints are off and every question asks how sure you
      were, so the result separates confident misses from fragile recall.
    </p>
  </header>

  {#if error}<ErrorBanner {error} />{/if}

  {#if loading}
    <p class="text-sm text-muted">Looking for an unfinished probe…</p>
  {:else if !probeState}
    <section class="rounded-2xl border border-line bg-surface p-5 shadow-card sm:p-6">
      <h2 class="font-display text-xl text-fg">Start a 5-minute diagnostic</h2>
      <p class="mt-2 text-sm leading-relaxed text-muted">
        The probe uses your course material and the same verified quiz pipeline as practice.
        It takes about five questions. You can leave and resume it later; an unfinished probe
        is reopened instead of building another one.
      </p>
      <ul class="mt-4 flex flex-col gap-2 text-sm text-fg-soft">
        <li class="flex gap-2"><Icon name="check" class="mt-0.5 h-4 w-4 shrink-0 text-success-text" /> No hints or explanations until it is submitted.</li>
        <li class="flex gap-2"><Icon name="check" class="mt-0.5 h-4 w-4 shrink-0 text-success-text" /> Confidence on every question.</li>
        <li class="flex gap-2"><Icon name="check" class="mt-0.5 h-4 w-4 shrink-0 text-success-text" /> Results show what to review first, with sources.</li>
      </ul>
      <Button class="mt-5" loading={starting} onclick={start}>
        <Icon name="target" class="h-4 w-4" /> Start cold probe
      </Button>
    </section>
  {:else if session}
    {#if completed}
      <section class="rounded-2xl border border-success/35 bg-success-soft/60 p-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 class="font-semibold text-fg">Probe complete</h2>
            <p class="mt-1 text-sm text-muted">
              These results are a starting point, not a final score. Review the confident misses first.
            </p>
          </div>
          <Button variant="secondary" loading={starting} onclick={start}>Start a new probe</Button>
        </div>
      </section>
    {:else}
      <section class="rounded-xl border border-accent-line bg-accent-soft/60 p-4 text-sm text-fg-soft">
        <p class="font-medium text-accent-text">Cold probe in progress</p>
        <p class="mt-1">Hints are off. Rate your confidence on every question before submitting; the rating never changes your score.</p>
        {#if !confidenceComplete}
          <p class="mt-2 text-xs font-medium text-warning-text">Rate every question to finish the probe.</p>
        {/if}
      </section>
    {/if}

    {#if targets.length}
      <details class="rounded-xl border border-line bg-surface p-4 text-sm">
        <summary class="cursor-pointer font-medium text-fg">Why these topics?</summary>
        <ul class="mt-3 flex flex-col gap-2">
          {#each targets as target}
            <li class="flex flex-wrap items-baseline gap-2 rounded-lg bg-surface-2 px-3 py-2">
              <span class="font-medium text-fg">{target.topic}</span>
              <span class="text-xs text-muted">{target.capability}</span>
              <span class="text-xs text-subtle">{target.reason}</span>
            </li>
          {/each}
        </ul>
      </details>
    {/if}

    <Quiz
      {session}
      sources={[]}
      {courseId}
      requireConfidence
      allowHelp={false}
    />
  {/if}
</div>

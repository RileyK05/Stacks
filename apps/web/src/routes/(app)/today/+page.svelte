<script lang="ts">
  import { onMount } from 'svelte';
  import { api } from '$lib/api/client';
  import type { components } from '$lib/api/schema';
  import EmptyState from '@stacks/ui/EmptyState.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '@stacks/ui/Icon.svelte';
  import PageHeader from '@stacks/ui/PageHeader.svelte';
  import Skeleton from '@stacks/ui/Skeleton.svelte';
  import StudyQueue from '$lib/components/StudyQueue.svelte';
  import { toast } from '$lib/stores/toast.svelte';
  import { KIND_LABELS, daysUntil, formatDue, localToday } from '$lib/utils/assessments';
  import { agenda, type AgendaGroup } from '$lib/utils/agenda';

  // One page for "what should I do now", across every course: the ranked
  // study queue and the dated work ahead. Both come from the account's own
  // records; nothing here calls a model.

  type Queue = components['schemas']['StudyQueue'];
  type Upcoming = components['schemas']['UpcomingAssessment'];

  const HORIZONS = [
    { days: 7, label: 'This week' },
    { days: 14, label: 'Two weeks' },
    { days: 30, label: 'A month' }
  ] as const;
  type Horizon = (typeof HORIZONS)[number]['days'];

  let horizon = $state<Horizon>(7);
  let queue = $state<Queue | null>(null);
  let upcoming = $state<Upcoming[]>([]);
  let loading = $state(true);
  let error = $state<unknown>(null);
  let finishing = $state<string | null>(null);
  let request = 0;

  const today = localToday();
  const groups = $derived<AgendaGroup<Upcoming>[]>(agenda(upcoming, today));
  const items = $derived(queue?.items ?? []);
  const dueSoon = $derived(upcoming.filter((item) => item.due_date && daysUntil(item.due_date, today) <= 2).length);

  async function load(days: Horizon) {
    const mine = ++request;
    error = null;
    try {
      const [queueRes, upcomingRes] = await Promise.all([
        api.GET('/study/queue', { params: { query: { days, limit: 20 } } }),
        api.GET('/assessments/upcoming', { params: { query: { days, start: today } } })
      ]);
      if (mine !== request) return;
      queue = queueRes.data ?? null;
      upcoming = upcomingRes.data ?? [];
    } catch (caught) {
      if (mine === request) error = caught;
    } finally {
      if (mine === request) loading = false;
    }
  }

  function choose(days: Horizon) {
    if (days === horizon) return;
    horizon = days;
    void load(days);
  }

  async function markDone(item: Upcoming) {
    if (finishing) return;
    finishing = item.assessment_id;
    try {
      await api.PATCH('/courses/{course_id}/assessments/{assessment_id}', {
        params: { path: { course_id: item.course_id, assessment_id: item.assessment_id } },
        body: { status: 'done' }
      });
      upcoming = upcoming.filter((row) => row.assessment_id !== item.assessment_id);
      toast(`Marked “${item.title}” done.`);
      void load(horizon);
    } catch (caught) {
      error = caught;
    } finally {
      finishing = null;
    }
  }

  onMount(() => void load(horizon));
</script>

<svelte:head><title>Today · Stacks</title></svelte:head>

<PageHeader
  title="Today"
  eyebrow={new Intl.DateTimeFormat(undefined, { weekday: 'long', month: 'long', day: 'numeric' }).format(new Date())}
  description="What to study next and what is due, across every course."
>
  {#snippet actions()}
    <div class="inline-flex rounded-lg border border-line bg-surface p-0.5 shadow-card" role="group" aria-label="How far ahead">
      {#each HORIZONS as option (option.days)}
        <button
          type="button"
          aria-pressed={horizon === option.days}
          onclick={() => choose(option.days)}
          class={`rounded-md px-2.5 py-1 text-[13px] font-medium transition-colors ${
            horizon === option.days ? 'bg-accent-soft text-accent-text' : 'text-muted hover:text-fg'
          }`}
        >
          {option.label}
        </button>
      {/each}
    </div>
  {/snippet}
</PageHeader>

<div class="mt-6 flex flex-col gap-8">
  {#if error}<ErrorBanner {error} />{/if}

  {#if loading}
    <div class="grid gap-2.5 lg:grid-cols-2">
      {#each [0, 1, 2, 3] as index (index)}<Skeleton class="h-20 rounded-xl" />{/each}
    </div>
  {:else if items.length === 0 && upcoming.length === 0}
    <EmptyState
      icon="calendar-check"
      title="Nothing is waiting"
      message="Add a syllabus to a course, set a due date, or take a practice quiz. What to do next shows up here."
    />
  {:else}
    {#if dueSoon > 0}
      <p class="inline-flex items-center gap-2 self-start rounded-lg bg-warning-soft px-3 py-1.5 text-[13px] font-medium text-warning-text">
        <Icon name="clock" class="h-4 w-4" />
        {dueSoon === 1 ? 'One thing is' : `${dueSoon} things are`} due in the next two days.
      </p>
    {/if}

    {#if items.length > 0}
      <StudyQueue
        {items}
        title="Study next"
        subtitle="Ranked from deadlines, weak topics, missing readings, due cards and open checks."
      />
    {/if}

    <section>
      <div class="mb-3">
        <h2 class="font-display text-xl font-medium tracking-tight text-fg">Due</h2>
        <p class="mt-0.5 text-[13px] text-muted">Open, dated work from every course’s Assessments tab.</p>
      </div>
      {#if groups.length === 0}
        <p class="rounded-xl border border-dashed border-line px-4 py-6 text-center text-sm text-muted">
          Nothing dated in this window.
        </p>
      {:else}
        <div class="flex flex-col gap-5">
          {#each groups as group (group.key)}
            <div>
              <h3 class={`mb-2 text-[11px] font-semibold uppercase tracking-[0.13em] ${group.key === 'today' ? 'text-warning-text' : 'text-subtle'}`}>
                {group.label}
              </h3>
              <ul class="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface shadow-card">
                {#each group.items as item (item.assessment_id)}
                  <li class="flex items-center gap-3 px-4 py-3">
                    <button
                      type="button"
                      class="flex h-5 w-5 shrink-0 items-center justify-center rounded-md border border-line-strong text-transparent transition-colors hover:border-accent hover:text-accent-text disabled:opacity-50"
                      aria-label={`Mark ${item.title} done`}
                      title="Mark done"
                      disabled={finishing === item.assessment_id}
                      onclick={() => markDone(item)}
                    >
                      <Icon name="check" class="h-3.5 w-3.5" />
                    </button>
                    <a href={`/courses/${item.course_id}?tab=assessments`} class="group min-w-0 flex-1">
                      <span class="block truncate text-sm font-medium text-fg group-hover:text-accent-text">{item.title}</span>
                      <span class="mt-0.5 block truncate text-xs text-muted">
                        {item.course_name} · {KIND_LABELS[item.kind]}{item.weight !== null ? ` · ${item.weight}% of the grade` : ''}
                      </span>
                    </a>
                    <span class="shrink-0 text-xs text-subtle">{formatDue(item.due_date, item.due_time)}</span>
                  </li>
                {/each}
              </ul>
            </div>
          {/each}
        </div>
      {/if}
    </section>
  {/if}
</div>

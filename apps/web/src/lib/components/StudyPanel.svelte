<script lang="ts">
  import { onMount } from 'svelte';
  import EmptyState from '@stacks/ui/EmptyState.svelte';
  import Spinner from '@stacks/ui/Spinner.svelte';
  import { api, type Schemas } from '$lib/api';
  import ProblemNotice from '$lib/components/ProblemNotice.svelte';
  import { problemFrom, type Problem } from '$lib/errors';

  // What to study next: due flashcards, upcoming assessments, weak topics.
  // Built from the course's own data; it never calls a model.

  let { courseId }: { courseId: string } = $props();

  let queue = $state<Schemas['StudyQueue'] | null>(null);
  let problem = $state<Problem | null>(null);

  onMount(async () => {
    try {
      const { data } = await api.GET('/courses/{course_id}/study-queue', {
        params: { path: { course_id: courseId }, query: { days: 14 } }
      });
      queue = data ?? null;
    } catch (err) {
      problem = problemFrom(err);
    }
  });
</script>

<ProblemNotice {problem} />
{#if !queue && !problem}
  <div class="flex justify-center py-8"><Spinner /></div>
{:else if queue && (queue.items ?? []).length === 0}
  <EmptyState title="Nothing due" message="As you chat, add assessments and review cards, the next things to study show up here." icon="target" />
{:else if queue}
  <p class="mb-3 text-sm text-muted">The next {queue.days} days.</p>
  <ul class="divide-y divide-line rounded-xl border border-line bg-surface">
    {#each queue.items ?? [] as item, i (i)}
      <li class="px-4 py-3">
        <div class="flex items-baseline justify-between gap-3">
          <p class="text-sm font-medium text-fg">{item.title}</p>
          {#if item.due_date}<span class="shrink-0 text-xs text-muted">due {item.due_date}</span>{/if}
        </div>
        <p class="mt-0.5 text-xs text-muted">{item.reason}</p>
      </li>
    {/each}
  </ul>
{/if}

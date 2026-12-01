<script lang="ts">
  import { onMount } from 'svelte';
  import { api } from '$lib/api/client';
  import type { components } from '$lib/api/schema';
  import Icon from '@stacks/ui/Icon.svelte';
  import { formatDue } from '$lib/utils/assessments';

  type Upcoming = components['schemas']['UpcomingAssessment'];

  let { onask }: { onask: (text: string) => void } = $props();
  let items = $state<Upcoming[] | null>(null);

  let failed = $state(false);

  onMount(async () => {
    try {
      const { data } = await api.GET('/assessments/upcoming', { params: { query: { days: 14 } } });
      items = data ?? [];
    } catch {
      failed = true;
    }
  });
</script>

<section class="rounded-2xl border border-line bg-surface p-4 shadow-card">
  <h2 class="flex items-center gap-2 text-[13px] font-semibold text-fg">
    <Icon name="clock" class="h-4 w-4 text-accent-text" /> Next two weeks
  </h2>
  {#if failed}
    <p class="mt-2 text-xs text-muted">Couldn’t load deadlines. Reload the page to try again.</p>
  {:else if items === null}
    <p class="mt-2 text-xs text-subtle">Checking…</p>
  {:else if items.length === 0}
    <p class="mt-2 text-xs leading-relaxed text-muted">
      Nothing dated. Deadlines come from your syllabus, Canvas, or what you tell the assistant.
    </p>
  {:else}
    <ul class="mt-2 flex flex-col gap-1.5">
      {#each items.slice(0, 6) as item (item.assessment_id)}
        <li class="flex min-w-0 items-baseline gap-2 text-[13px]">
          <span class="shrink-0 text-xs text-subtle">{formatDue(item.due_date, item.due_time)}</span>
          <a href={`/courses/${item.course_id}?tab=assessments`} class="min-w-0 truncate text-fg-soft hover:text-accent-text" title={`${item.title} · ${item.course_name}`}>
            {item.title} <span class="text-subtle">· {item.course_name}</span>
          </a>
        </li>
      {/each}
    </ul>
    <button
      type="button"
      class="mt-3 inline-flex items-center gap-1.5 text-xs font-medium text-accent-text hover:underline"
      onclick={() => onask('Make me a study plan for the next week')}
    >
      <Icon name="target" class="h-3.5 w-3.5" /> Plan my week around these
    </button>
  {/if}
</section>

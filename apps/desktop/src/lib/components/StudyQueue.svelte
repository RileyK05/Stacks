<script lang="ts">
  import type { components } from '$lib/api/schema';
  import Icon, { type IconName } from '$lib/components/Icon.svelte';

  type Item = components['schemas']['StudyQueueItem'];
  interface Props {
    items: Item[];
    title?: string;
    subtitle?: string;
    showCourse?: boolean;
  }
  let {
    items,
    title = 'This week',
    subtitle = 'Ranked from deadlines, weak topics, missing readings, and open checks.',
    showCourse = true
  }: Props = $props();

  const icons: Record<string, IconName> = {
    assessment: 'calendar',
    probe: 'target',
    review: 'rotate-ccw',
    reading: 'file-text',
    experiment: 'bookmark',
    flashcards: 'layers'
  };
  const tones: Record<string, string> = {
    assessment: 'bg-warning-soft text-warning-text',
    probe: 'bg-accent-soft text-accent-text',
    review: 'bg-danger-soft text-danger-text',
    reading: 'bg-surface-3 text-muted',
    experiment: 'bg-surface-2 text-muted',
    flashcards: 'bg-accent-soft text-accent-text'
  };
</script>

<section>
  <div class="mb-3 flex flex-wrap items-end justify-between gap-2">
    <div>
      <h2 class="font-display text-xl font-medium tracking-tight text-fg">{title}</h2>
      <p class="mt-0.5 text-[13px] text-muted">{subtitle}</p>
    </div>
    <span class="text-[11px] text-subtle">Updates as you study</span>
  </div>
  <ul class="grid gap-2.5 lg:grid-cols-2">
    {#each items as item, index (item.course_id + item.kind + item.title + index)}
      <li>
        <a
          href={item.action.href}
          class="group flex items-start gap-3 rounded-xl border border-line bg-surface p-3.5 shadow-card transition-all hover:-translate-y-px hover:border-accent-line hover:shadow-lift"
        >
          <span class={`mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${tones[item.kind] ?? 'bg-surface-2 text-muted'}`}>
            <Icon name={icons[item.kind] ?? 'sparkles'} class="h-4 w-4" />
          </span>
          <span class="min-w-0 flex-1">
            <span class="line-clamp-2 text-[13.5px] font-medium leading-snug text-fg group-hover:text-accent-text">{item.title}</span>
            <span class="mt-1 block text-[12px] leading-relaxed text-muted">{item.reason}</span>
            {#if showCourse}
              <span class="mt-1 block text-[11px] text-subtle">{item.course_name}</span>
            {/if}
          </span>
          <span class="flex shrink-0 items-center gap-1 pt-0.5 text-[11px] font-medium text-accent-text">
            {item.action.label}
            <Icon name="arrow-right" class="h-3 w-3" />
          </span>
        </a>
      </li>
    {/each}
  </ul>
</section>

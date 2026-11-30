<script lang="ts">
  import { share } from '$lib/limits';

  let {
    label,
    used,
    budget,
    format
  }: { label: string; used: number; budget: number; format: (value: number) => string } = $props();

  const fraction = $derived(share(used, budget));
  const tone = $derived(fraction >= 1 ? 'bg-danger' : fraction >= 0.8 ? 'bg-warning' : 'bg-accent');
</script>

<div>
  <div class="flex items-baseline justify-between text-sm">
    <span class="font-medium text-fg">{label}</span>
    <span class="text-muted">{format(used)} of {format(budget)}</span>
  </div>
  <div
    class="mt-1.5 h-2 overflow-hidden rounded-full bg-surface-3"
    role="meter"
    aria-label={label}
    aria-valuemin={0}
    aria-valuemax={budget}
    aria-valuenow={Math.min(used, budget)}
  >
    <div class="h-full rounded-full {tone}" style="width: {fraction * 100}%"></div>
  </div>
</div>

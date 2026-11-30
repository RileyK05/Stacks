<script lang="ts">
  import Icon from '@stacks/ui/Icon.svelte';
  import type { Problem } from '$lib/errors';

  // A plan limit (credits, storage, rate) gets its own explanation and a
  // way to act on it; any other failure shows the server's reason.
  let { problem }: { problem: Problem | null } = $props();
</script>

{#if problem}
  {#if problem.limit}
    <div
      role="alert"
      data-limit={problem.limit.kind}
      class="flex gap-3 rounded-xl border border-warning/40 bg-warning-soft px-4 py-3 text-sm text-warning-text"
    >
      <Icon name="alert-triangle" class="mt-0.5 h-4 w-4 shrink-0" />
      <div class="min-w-0">
        <p class="font-semibold">{problem.limit.title}</p>
        <p class="mt-0.5">{problem.limit.message}</p>
        {#if problem.limit.action}
          <a class="mt-1 inline-block font-medium underline" href={problem.limit.action.href}>{problem.limit.action.label}</a>
        {/if}
      </div>
    </div>
  {:else}
    <div role="alert" class="flex gap-3 rounded-xl border border-danger/40 bg-danger-soft px-4 py-3 text-sm text-danger-text">
      <Icon name="alert-circle" class="mt-0.5 h-4 w-4 shrink-0" />
      <p class="min-w-0 break-words">{problem.message}</p>
    </div>
  {/if}
{/if}

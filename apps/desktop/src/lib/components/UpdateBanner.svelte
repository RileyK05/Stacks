<script lang="ts">
  import { slide } from 'svelte/transition';
  import Button from '@stacks/ui/Button.svelte';
  import Icon from '@stacks/ui/Icon.svelte';
  import { updates } from '$lib/stores/updates.svelte';
  import { notesSummary, percent } from '$lib/utils/updates';

  let progress = $derived(percent(updates.downloaded, updates.total));
  let summary = $derived(notesSummary(updates.info?.notes ?? null));
</script>

{#if updates.showBanner && updates.info}
  <div
    transition:slide={{ duration: 180 }}
    class="mb-5 flex flex-wrap items-center gap-3 rounded-xl border border-accent-line bg-accent-soft px-4 py-3 text-sm text-fg"
    role="status"
  >
    <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-surface text-accent-text">
      <Icon name="download" class="h-4 w-4" />
    </span>
    <div class="min-w-0 flex-1">
      {#if updates.phase === 'downloading'}
        <p class="font-medium">
          Downloading Stacks {updates.info.version}{progress === null ? '…' : ` · ${progress}%`}
        </p>
        <div class="mt-1.5 h-1.5 overflow-hidden rounded-full bg-surface">
          <div
            class="h-full rounded-full bg-accent transition-[width] duration-200"
            style:width={progress === null ? '15%' : `${progress}%`}
          ></div>
        </div>
      {:else if updates.phase === 'installing'}
        <p class="font-medium">Installing Stacks {updates.info.version}. Stacks restarts in a moment.</p>
      {:else}
        <p class="font-medium">Stacks {updates.info.version} is available</p>
        <p class="truncate text-muted">
          {summary || `You have ${updates.info.current_version}. Your library stays as it is.`}
        </p>
      {/if}
    </div>
    {#if updates.phase === 'available'}
      <div class="flex items-center gap-2">
        <Button variant="ghost" size="sm" onclick={() => (updates.dismissed = true)}>Later</Button>
        <Button size="sm" onclick={() => updates.install()}>Restart to update</Button>
      </div>
    {/if}
  </div>
{/if}

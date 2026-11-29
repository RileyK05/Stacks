<script lang="ts">
  import { onMount } from 'svelte';
  import { api } from '$lib/api/client';
  import Button from '$lib/components/Button.svelte';
  import Card from '$lib/components/Card.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import {
    deviceName,
    encoderLine,
    gpuStatusText,
    headline,
    roleLabel,
    type EncodersInfo
  } from '$lib/utils/encoders';

  let view = $state<EncodersInfo | null>(null);
  let error = $state('');
  let refreshing = $state(false);

  onMount(refresh);

  async function refresh() {
    refreshing = true;
    try {
      const { data, error: err } = await api.GET('/settings/encoders');
      if (err || !data) throw err ?? new Error('empty response');
      view = data;
      error = '';
    } catch {
      error = 'Could not read where search runs.';
    } finally {
      refreshing = false;
    }
  }

  let summary = $derived(view ? headline(view) : null);
  const toneClass = { gpu: 'text-success-text', cpu: 'text-fg', warn: 'text-warning-text' } as const;
</script>

<Card
  title="Search on this computer"
  description="Stacks runs search and reranking on your graphics card when one works, and on the CPU otherwise. Either way, nothing leaves your computer."
>
  {#snippet actions()}
    <Button variant="ghost" size="sm" onclick={refresh} loading={refreshing} aria-label="Refresh">
      <Icon name="refresh" class="h-4 w-4" />
    </Button>
  {/snippet}

  {#if !view || !summary}
    <p class="text-sm text-muted">{error || 'Checking…'}</p>
  {:else}
    <div class="flex flex-col gap-4">
      <p class={`flex items-start gap-2 text-sm font-medium ${toneClass[summary.tone]}`}>
        <Icon
          name={summary.tone === 'warn' ? 'alert-triangle' : summary.tone === 'gpu' ? 'check' : 'cpu'}
          class="mt-0.5 h-4 w-4 shrink-0"
        />
        <span>{summary.text}</span>
      </p>

      <dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm">
        {#each view.encoders as encoder (encoder.role)}
          <dt class="text-muted">{roleLabel(encoder.role)}</dt>
          <dd class="min-w-0 truncate text-fg">{encoderLine(encoder)}</dd>
        {/each}
      </dl>

      {#if view.gpus.length}
        <ul class="flex flex-col gap-2">
          {#each view.gpus as gpu (gpu.device + gpu.runtime)}
            <li class="rounded-lg bg-surface-2 px-3 py-2 text-sm">
              <div class="flex flex-wrap items-baseline justify-between gap-x-3">
                <span class="font-medium text-fg">{deviceName(gpu.device)}</span>
                <span class="text-xs text-subtle">{gpu.runtime}</span>
              </div>
              <p
                class={`mt-0.5 text-xs ${gpu.status === 'failed' ? 'text-warning-text' : 'text-muted'}`}
                title={gpu.detail || undefined}
              >
                {gpuStatusText(gpu)}
              </p>
            </li>
          {/each}
        </ul>
      {/if}

      {#if error}<p class="text-sm text-danger-text">{error}</p>{/if}
    </div>
  {/if}
</Card>

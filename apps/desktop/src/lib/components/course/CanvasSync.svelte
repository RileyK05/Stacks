<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { api } from '$lib/api/client';
  import type { components } from '$lib/api/schema';
  import Button from '$lib/components/Button.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { confirmDialog } from '$lib/stores/confirm.svelte';
  import { isSyncing, jobText, syncSummary } from '$lib/utils/canvas';
  import { timeAgo } from '$lib/utils/format';

  interface Props {
    courseId: string;
    /** Called when a sync finishes, so the page re-reads sources and assessments. */
    onsynced?: () => void;
  }

  let { courseId, onsynced }: Props = $props();

  type Link = components['schemas']['CanvasCourseLink'];
  let link = $state<Link | null>(null);
  let error = $state<unknown>(null);
  let timer: ReturnType<typeof setTimeout> | null = null;
  let destroyed = false;

  onMount(() => {
    void load();
  });
  onDestroy(() => {
    destroyed = true;
    if (timer) clearTimeout(timer);
  });

  async function load() {
    try {
      const { data, error: err } = await api.GET('/courses/{course_id}/canvas', {
        params: { path: { course_id: courseId } }
      });
      if (err || !data || destroyed) return;
      const wasSyncing = isSyncing(link?.job);
      link = data;
      if (isSyncing(data.job)) {
        timer = setTimeout(() => void load(), 1500);
      } else if (wasSyncing) {
        onsynced?.();
      }
    } catch {
      // The line stays as it was; the next sync or visit reads it again.
    }
  }

  async function sync() {
    try {
      const { data, error: err } = await api.POST('/courses/{course_id}/canvas/sync', {
        params: { path: { course_id: courseId } }
      });
      if (err || !data) throw err ?? new Error('Could not start the sync.');
      link = data;
      error = null;
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => void load(), 800);
    } catch (caught) {
      error = caught;
    }
  }

  async function unlink() {
    const ok = await confirmDialog({
      title: 'Stop syncing with Canvas?',
      message: 'Everything already synced stays in this course. You can link it again from Settings.',
      confirmLabel: 'Stop syncing'
    });
    if (!ok) return;
    const { error: err } = await api.DELETE('/courses/{course_id}/canvas', {
      params: { path: { course_id: courseId } }
    });
    if (err) error = err;
    else link = { linked: false };
  }

  let syncing = $derived(isSyncing(link?.job));
  let failed = $derived(link?.job?.state === 'failed' || Boolean(link?.last_result?.error));
</script>

{#if link?.linked}
  <div class="flex flex-col gap-2">
    <div class="flex flex-wrap items-center gap-2 rounded-xl border border-line bg-surface-2 px-4 py-2.5 text-sm text-muted">
      <Icon name="globe" class={`h-4 w-4 ${failed ? 'text-danger-text' : 'text-subtle'}`} />
      <span class="min-w-0 flex-1 break-words">
        <span class="font-medium text-fg">Canvas</span>
        {#if syncing}
          · {jobText(link.job)}…
        {:else}
          {#if link.last_synced_at}· synced {timeAgo(link.last_synced_at)}{/if}
          {#if link.last_result}· {syncSummary(link.last_result)}{/if}
        {/if}
      </span>
      <Button variant="secondary" size="sm" onclick={sync} loading={syncing} disabled={syncing}>
        <Icon name="refresh" class="h-4 w-4" /> Sync now
      </Button>
      <Button variant="ghost" size="sm" onclick={unlink} disabled={syncing} title="Stop following this Canvas course">
        Unlink
      </Button>
    </div>
    {#if !syncing && (link.last_result?.skipped?.length || link.last_result?.notes?.length)}
      <details class="px-1 text-xs text-subtle">
        <summary class="cursor-pointer select-none">What the last sync left out</summary>
        <ul class="mt-1.5 flex flex-col gap-1 pl-4">
          {#each link.last_result?.notes ?? [] as note (note)}
            <li class="list-disc">{note}</li>
          {/each}
          {#each link.last_result?.skipped ?? [] as item (item.name + item.reason)}
            <li class="list-disc"><span class="text-muted">{item.name}</span>: {item.reason}</li>
          {/each}
        </ul>
      </details>
    {/if}
    {#if error}<ErrorBanner {error} />{/if}
  </div>
{/if}

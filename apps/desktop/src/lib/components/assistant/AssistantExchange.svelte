<script lang="ts">
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Spinner from '$lib/components/Spinner.svelte';
  import AssistantReply from '$lib/components/assistant/AssistantReply.svelte';
  import type { AssistantChats, AssistantTurn, Proposal } from '$lib/stores/assistant.svelte';
  import { toast } from '$lib/stores/toast.svelte';

  /** One message and its reply: shared by the Assistant page and the side
   * panel, so both show steps, approval cards and errors the same way. */
  let {
    turn,
    chats,
    compact = false,
    onretry
  }: { turn: AssistantTurn; chats: AssistantChats; compact?: boolean; onretry?: () => void } = $props();

  async function decide(proposal: Proposal, decision: 'approve' | 'skip', arg?: string) {
    try {
      await chats.decide(turn, proposal, decision, arg);
    } catch (caught) {
      toast(caught instanceof Error ? caught.message : 'That could not be done. Try again.', 'error');
    }
  }

  async function retry() {
    onretry?.();
    await chats.retry(turn);
  }
</script>

<article class={`flex animate-rise flex-col ${compact ? 'gap-3' : 'gap-4'}`}>
  <div class="flex flex-col items-end gap-1">
    {#if turn.where || turn.selection}
      <p class="flex max-w-[85%] items-center gap-1 truncate text-[11px] text-subtle" title={turn.selection || undefined}>
        <Icon name="link" class="h-3 w-3 shrink-0" />
        <span class="truncate">
          {turn.where ? `From ${turn.where}` : 'With your selection'}{turn.where && turn.selection ? ' · with your selection' : ''}
        </span>
      </p>
    {/if}
    <p
      class={`max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-tr-md bg-accent-soft px-4 py-2.5 leading-relaxed text-fg [overflow-wrap:anywhere] ${compact ? 'text-[14px]' : 'text-[15px]'}`}
    >{turn.question}</p>
  </div>
  <div class="flex gap-3">
    {#if !compact}
      <span class="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-accent text-on-accent shadow-card" aria-hidden="true">
        <Icon name="sparkles" class="h-4 w-4" />
      </span>
    {/if}
    {#if turn.error || turn.stopped}
      <div class="flex flex-col items-start gap-2">
        {#if turn.stopped}<p class="text-sm text-muted" role="status">Reply stopped.</p>{:else}<ErrorBanner error={turn.error} />{/if}
        <button
          type="button"
          onclick={retry}
          disabled={chats.sending}
          class="inline-flex items-center gap-1.5 rounded-lg px-2 py-1 text-xs font-medium text-muted hover:bg-surface-2 hover:text-fg disabled:opacity-50"
        >
          <Icon name="rotate-ccw" class="h-3.5 w-3.5" /> Try again
        </button>
      </div>
    {:else if turn.reply === null}
      <div class="flex flex-col gap-1.5 py-1" role="status" aria-live="polite">
        {#each turn.activity as line, index (index)}
          {@const current = index === turn.activity.length - 1}
          <p class={`flex items-center gap-2 text-sm ${current ? 'text-muted' : 'text-subtle'}`}>
            {#if current}<Spinner class="h-3.5 w-3.5" />{:else}<Icon name="check" class="h-3.5 w-3.5" />{/if}
            {line}
          </p>
        {/each}
        <button
          type="button"
          onclick={() => chats.stop(turn)}
          class="self-start rounded-lg px-2 py-1 text-xs font-medium text-muted hover:bg-surface-2 hover:text-fg"
        >Stop</button>
      </div>
    {:else}
      <AssistantReply {turn} ondecide={decide} />
    {/if}
  </div>
</article>

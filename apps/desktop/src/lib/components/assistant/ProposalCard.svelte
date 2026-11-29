<script lang="ts">
  import Icon from '$lib/components/Icon.svelte';
  import Spinner from '$lib/components/Spinner.svelte';
  import type { Proposal } from '$lib/stores/assistant.svelte';
  import { toolIcon } from '$lib/utils/assistant';

  let {
    proposal,
    busy = false,
    ondecide
  }: {
    proposal: Proposal;
    busy?: boolean;
    ondecide: (decision: 'approve' | 'skip', arg?: string) => void;
  } = $props();

  let editing = $state(false);
  let draft = $state('');
  let pending = $derived(proposal.status === 'pending' && !busy);

  function edit() {
    draft = proposal.arg;
    editing = true;
  }

  function approve() {
    ondecide('approve', editing ? draft.trim() : undefined);
    editing = false;
  }
</script>

<div
  class={`rounded-xl border px-3.5 py-3 ${
    proposal.status === 'pending' ? 'border-accent-line bg-accent-soft/40' : 'border-line bg-surface'
  }`}
  role="group"
  aria-label="Waiting for your approval"
>
  <div class="flex items-start gap-2.5">
    <span class="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-surface text-accent-text ring-1 ring-line">
      <Icon name={toolIcon(proposal.tool)} class="h-3.5 w-3.5" />
    </span>
    <div class="min-w-0 flex-1">
      <p class="text-[13px] font-medium leading-snug text-fg [overflow-wrap:anywhere]">{proposal.title}</p>
      {#if proposal.status === 'pending' && !busy}
        <p class="mt-0.5 text-xs text-muted">Nothing happens until you approve it.</p>
      {:else if busy || proposal.status === 'running'}
        <p class="mt-0.5 flex items-center gap-1.5 text-xs text-muted"><Spinner class="h-3 w-3" /> Working on it…</p>
      {:else if proposal.status === 'approved'}
        <p class="mt-0.5 flex items-center gap-1 text-xs text-success-text"><Icon name="check" class="h-3.5 w-3.5" /> Done{proposal.result ? ` · ${proposal.result}` : ''}</p>
      {:else if proposal.status === 'skipped'}
        <p class="mt-0.5 text-xs text-subtle">Skipped. Nothing was changed.</p>
      {:else}
        <p class="mt-0.5 text-xs text-danger-text">Couldn't do it: {proposal.result || 'something went wrong'}</p>
      {/if}
    </div>
  </div>

  {#if editing && pending}
    <label class="mt-2.5 block">
      <span class="sr-only">Edit before approving</span>
      <textarea
        bind:value={draft}
        rows="2"
        maxlength="2000"
        class="w-full resize-y rounded-lg border border-line-strong bg-surface px-2.5 py-1.5 text-[13px] text-fg focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/15"
      ></textarea>
    </label>
  {/if}

  {#if pending}
    <div class="mt-2.5 flex flex-wrap items-center gap-1.5">
      <button
        type="button"
        onclick={approve}
        disabled={editing && !draft.trim()}
        class="inline-flex items-center gap-1 rounded-lg bg-accent px-2.5 py-1 text-xs font-semibold text-on-accent hover:bg-accent-hover disabled:opacity-50"
      >
        <Icon name="check" class="h-3.5 w-3.5" /> {editing ? 'Approve edit' : 'Approve'}
      </button>
      {#if proposal.editable && !editing}
        <button type="button" onclick={edit} class="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs font-medium text-muted hover:bg-surface-2 hover:text-fg">
          <Icon name="pencil" class="h-3.5 w-3.5" /> Edit
        </button>
      {/if}
      <button
        type="button"
        onclick={() => (editing ? (editing = false) : ondecide('skip'))}
        class="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs font-medium text-muted hover:bg-surface-2 hover:text-fg"
      >
        {editing ? 'Cancel' : 'Skip'}
      </button>
    </div>
  {/if}
</div>

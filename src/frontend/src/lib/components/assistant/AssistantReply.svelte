<script lang="ts">
  import Icon from '$lib/components/Icon.svelte';
  import RichText from '$lib/components/RichText.svelte';
  import ProposalCard from '$lib/components/assistant/ProposalCard.svelte';
  import type { AssistantTurn, Proposal } from '$lib/stores/assistant.svelte';
  import { stepLine, toolIcon, usageLine } from '$lib/utils/assistant';

  let {
    turn,
    ondecide
  }: {
    turn: AssistantTurn;
    ondecide?: (proposal: Proposal, decision: 'approve' | 'skip', arg?: string) => void;
  } = $props();

  let reply = $derived(turn.reply);
  let tutor = $derived(reply?.tutor ?? null);
  let showSources = $state(false);
  let cost = $derived(usageLine(reply?.usage));
  let changes = $derived(reply?.changes ?? []);
  let sources = $derived(reply?.sources ?? []);
  let steps = $derived(reply?.steps ?? []);
  let workspace = $derived(tutor?.workspace_titles ?? []);
  let proposals = $derived(reply?.proposals ?? []);
  let navigate = $derived(reply?.navigate ?? null);
</script>

{#if reply}
  <div class="flex min-w-0 flex-1 flex-col gap-3">
    {#if tutor}
      <p class="inline-flex items-center gap-1.5 self-start rounded-full bg-accent-soft px-2.5 py-1 text-xs font-medium text-accent-text">
        <Icon name="sparkles" class="h-3.5 w-3.5" /> Answered by the {tutor.course_name} tutor
      </p>
    {/if}

    {#if tutor?.no_match}
      <p class="flex items-start gap-2 rounded-xl border border-line bg-surface-2 px-3.5 py-3 text-[14px] leading-relaxed text-muted">
        <Icon name="search" class="mt-0.5 h-4 w-4 shrink-0 text-subtle" />
        <span>Nothing in {tutor.course_name}'s material matches that. Try other words, or add the source that covers it.</span>
      </p>
    {:else}
      <RichText text={reply.text} sources={tutor ? turn.tutorCitations : sources} class="text-[15px] prose-p:leading-relaxed" />
    {/if}

    {#if proposals.length > 0}
      <div class="flex flex-col gap-2">
        {#each proposals as proposal (proposal.proposal_id)}
          <ProposalCard
            {proposal}
            busy={turn.deciding.includes(proposal.proposal_id)}
            ondecide={(decision, arg) => ondecide?.(proposal, decision, arg)}
          />
        {/each}
      </div>
    {/if}

    {#if navigate}
      <a
        href={navigate.href}
        class="inline-flex items-center gap-2 self-start rounded-lg border border-line bg-surface px-2.5 py-1.5 text-xs font-medium text-fg-soft shadow-card hover:border-accent-line hover:text-fg"
      >
        <Icon name={navigate.auto ? 'check' : 'arrow-right'} class="h-3.5 w-3.5 text-accent-text" />
        {navigate.auto ? 'Opened' : 'Open'} {navigate.label}
      </a>
    {/if}

    {#if changes.length > 0}
      <ul class="flex flex-col gap-1.5">
        {#each changes as change (change)}
          <li class="inline-flex items-start gap-2 self-start rounded-lg bg-success-soft px-2.5 py-1.5 text-xs text-success-text">
            <Icon name="check" class="mt-px h-3.5 w-3.5 shrink-0" />{change}
          </li>
        {/each}
      </ul>
    {/if}

    {#if tutor}
      <a
        href={`/courses/${tutor.course_id}?chat=${tutor.conversation_id}`}
        class="flex items-center gap-3 self-start rounded-xl border border-line bg-surface px-3 py-2.5 shadow-card transition-all hover:border-accent-line hover:shadow-lift"
      >
        <span class="flex h-8 w-8 items-center justify-center rounded-lg bg-accent-soft text-accent-text">
          <Icon name="panel-right" class="h-4 w-4" />
        </span>
        <span class="min-w-0">
          <span class="block text-[13px] font-semibold text-fg">
            {workspace.length ? 'Open in the course workspace' : `Continue in ${tutor.course_name}`}
          </span>
          <span class="block truncate text-xs text-muted">
            {workspace.length ? workspace.join(' · ') : 'Sources, follow-ups and saved work live with the course'}
          </span>
        </span>
        <Icon name="arrow-right" class="ml-1 h-4 w-4 text-subtle" />
      </a>
    {/if}

    {#if !tutor && sources.length > 0}
      <div class="rounded-xl border border-line bg-surface">
        <button
          type="button"
          class="flex w-full items-center gap-2 px-3.5 py-2.5 text-[13px] font-medium text-muted hover:text-fg"
          aria-expanded={showSources}
          onclick={() => (showSources = !showSources)}
        >
          <Icon name="bookmark" class="h-4 w-4 text-subtle" /> Passages used
          <span class="rounded-full bg-surface-3 px-1.5 text-[11px] font-semibold">{sources.length}</span>
          <Icon name="chevron-down" class={`ml-auto h-4 w-4 text-subtle transition-transform ${showSources ? 'rotate-180' : ''}`} />
        </button>
        {#if showSources}
          <ol class="divide-y divide-line border-t border-line">
            {#each sources as source (source.chunk_id)}
              <li class="px-3.5 py-3">
                <div class="flex min-w-0 items-center gap-2 text-xs">
                  <span class="flex h-5 min-w-5 items-center justify-center rounded-md bg-accent-soft px-1 font-mono text-[11px] font-medium text-accent-text">{source.marker}</span>
                  <a class="truncate font-medium text-accent-text hover:underline" href={`/courses/${source.course_id}/sources/${source.source_id}?chunk=${source.chunk_id}`}>{source.filename}</a>
                  <span class="shrink-0 text-subtle">{source.label}</span>
                  <span class="ml-auto shrink-0 truncate text-subtle">{source.course_name}</span>
                </div>
                <p class="mt-2 border-l-2 border-line-strong pl-3 text-[13px] leading-relaxed text-muted [overflow-wrap:anywhere]">{source.text}</p>
              </li>
            {/each}
          </ol>
        {/if}
      </div>
    {/if}

    {#if steps.length > 0 || cost}
      <div>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg px-1.5 py-1 text-xs text-subtle hover:bg-surface-2 hover:text-muted"
          aria-expanded={turn.showSteps}
          onclick={() => (turn.showSteps = !turn.showSteps)}
        >
          <Icon name="layers" class="h-3.5 w-3.5" />
          {steps.length ? `Used ${steps.length} ${steps.length === 1 ? 'tool' : 'tools'}` : 'No tools needed'}{cost ? ` · ${cost}` : ''}
          <Icon name="chevron-down" class={`h-3.5 w-3.5 transition-transform ${turn.showSteps ? 'rotate-180' : ''}`} />
        </button>
        {#if turn.showSteps}
          <ol class="mt-1.5 flex flex-col gap-1 border-l border-line pl-3">
            {#each steps as step, index (index)}
              <li class={`flex items-start gap-2 text-xs ${step.ok === false ? 'text-subtle line-through decoration-line-strong' : 'text-muted'}`}>
                <Icon name={toolIcon(step.tool)} class="mt-px h-3.5 w-3.5 shrink-0 text-subtle" />
                <span class="[overflow-wrap:anywhere]">{stepLine(step)}</span>
              </li>
            {/each}
            {#if reply.usage?.model}
              <li class="flex items-center gap-2 text-xs text-subtle">
                <Icon name="cpu" class="h-3.5 w-3.5" /> {reply.usage.model}{reply.usage.fell_back_to_local ? ' (local fallback)' : ''}
              </li>
            {/if}
          </ol>
        {/if}
      </div>
    {/if}
  </div>
{/if}

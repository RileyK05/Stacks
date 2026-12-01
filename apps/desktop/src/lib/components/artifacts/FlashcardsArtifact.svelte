<script lang="ts">
  import { untrack } from 'svelte';
  import { api } from '$lib/api/client';
  import type { components } from '$lib/api/schema';
  import Button from '@stacks/ui/Button.svelte';
  import Icon from '@stacks/ui/Icon.svelte';
  import RichText from '@stacks/content/RichText.svelte';
  import type { FlashcardsContent } from '$lib/stores/artifact.svelte';

  type Queue = components['schemas']['FlashcardQueue'];
  type QueueCard = Queue['cards'][number];
  type Rating = 'again' | 'hard' | 'good' | 'easy';

  interface Props {
    deck: FlashcardsContent;
    editable?: boolean;
    onchange: () => void;
    oncite?: (n: number) => void;
    courseId?: string;
    artifactId?: string;
  }

  let { deck, editable = true, onchange, oncite, courseId, artifactId }: Props = $props();

  let mode = $state<'study' | 'edit'>('study');
  let order = $state<number[]>([]);
  let position = $state(0);
  let flipped = $state(false);
  let again = $state<Set<number>>(new Set());
  let previousCards = '';

  let queue = $state<Queue | null>(null);
  let queueLoading = $state(false);
  let queueError = $state('');
  let reviewBusy = $state(false);
  let reviewAhead = $state(false);

  const persistent = $derived(!!(courseId && artifactId));
  const spaced = $derived(persistent && !!queue && !queueError);
  const dueCards = $derived.by(() => {
    if (!queue) return [] as QueueCard[];
    return queue.cards.slice(0, queue.due_count);
  });
  const studyCards = $derived(
    spaced ? (reviewAhead ? queue?.cards ?? [] : dueCards) : []
  );

  $effect(() => {
    const signature = JSON.stringify(deck.cards);
    untrack(() => {
      if (signature === previousCards) return;
      previousCards = signature;
      order = deck.cards.map((_, i) => i);
      position = 0;
      flipped = false;
      again = new Set();
    });
  });

  $effect(() => {
    const currentMode = mode;
    const currentCourse = courseId;
    const currentArtifact = artifactId;
    untrack(() => {
      if (currentMode === 'study' && currentCourse && currentArtifact) {
        void loadQueue(currentCourse, currentArtifact);
      }
    });
  });

  const localCard = $derived(deck.cards[order[position] ?? 0]);
  const activeCard = $derived(spaced ? studyCards[position] : localCard);
  const queueCard = $derived(spaced ? (activeCard as QueueCard | undefined) : undefined);
  const card = $derived.by(() => {
    const source = spaced ? (activeCard as QueueCard | undefined) : localCard;
    if (!source) return undefined;
    return { front: source.front, back: source.back, sources: source.sources ?? [] };
  });
  const total = $derived(spaced ? studyCards.length : order.length);

  async function loadQueue(currentCourse: string, currentArtifact: string) {
    queueLoading = true;
    queueError = '';
    try {
      const { data, error } = await api.GET(
        '/courses/{course_id}/flashcards/{artifact_id}',
        {
          params: {
            path: { course_id: currentCourse, artifact_id: currentArtifact }
          }
        }
      );
      if (error || !data) throw error ?? new Error('Could not load the review schedule.');
      queue = data;
      position = 0;
      flipped = false;
    } catch (caught) {
      queueError =
        caught instanceof Error
          ? caught.message
          : 'Could not load the review schedule. Try again.';
    } finally {
      queueLoading = false;
    }
  }

  async function ratePersistent(rating: Rating) {
    if (!spaced || !queueCard || reviewBusy || !courseId || !artifactId) return;
    const reviewedKey = queueCard.card_key;
    reviewBusy = true;
    queueError = '';
    try {
      const { error } = await api.POST(
        '/courses/{course_id}/flashcards/{artifact_id}/review',
        {
          params: { path: { course_id: courseId, artifact_id: artifactId } },
          body: { card_key: reviewedKey, rating }
        }
      );
      if (error) throw error;
      if (queue) {
        // The due cards lead the queue; a card reviewed ahead of time was
        // never counted as due, so it leaves the count alone.
        const index = queue.cards.findIndex((item) => item.card_key === reviewedKey);
        const wasDue = index >= 0 && index < queue.due_count;
        queue = {
          ...queue,
          due_count: wasDue ? queue.due_count - 1 : queue.due_count,
          cards: queue.cards.filter((item) => item.card_key !== reviewedKey)
        };
      }
      position = 0;
      flipped = false;
    } catch (caught) {
      queueError =
        caught instanceof Error ? caught.message : 'Could not save that review. Try again.';
    } finally {
      reviewBusy = false;
    }
  }

  function next(knewIt: boolean) {
    const index = order[position];
    const updated = new Set(again);
    if (knewIt) updated.delete(index);
    else updated.add(index);
    again = updated;
    flipped = false;
    position = (position + 1) % Math.max(order.length, 1);
  }

  function shuffle() {
    const shuffled = [...order];
    for (let i = shuffled.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
    }
    order = shuffled;
    position = 0;
    flipped = false;
  }

  function onKey(event: KeyboardEvent) {
    if (mode !== 'study' || total === 0) return;
    if (
      (event.target as HTMLElement | null)?.closest(
        'input, textarea, select, button, a, [contenteditable="true"]'
      )
    )
      return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === ' ') {
      event.preventDefault();
      flipped = !flipped;
    } else if (!persistent && event.key === 'ArrowRight') next(true);
    else if (!persistent && event.key === 'ArrowLeft') next(false);
  }

  function addCard() {
    deck.cards.push({ front: 'Term or question', back: 'Definition or answer', sources: [] });
    onchange();
  }

  function removeCard(index: number) {
    deck.cards.splice(index, 1);
    onchange();
  }

  function dueLabel(value: string | null | undefined): string {
    if (!value) return '';
    const due = new Date(value);
    const days = Math.ceil((due.getTime() - Date.now()) / 86_400_000);
    if (days <= 0) return 'Due now';
    return `Next in ${days} day${days === 1 ? '' : 's'}`;
  }
</script>

<svelte:window onkeydown={onKey} />

<div class="flex flex-col gap-4">
  <div class="flex flex-wrap items-center gap-2">
    <div class="flex items-center gap-1 rounded-lg border border-line bg-surface p-0.5 shadow-card">
      {#each [['study', 'Study'], ['edit', 'Edit cards']] as [value, label] (value)}
        <button
          type="button"
          onclick={() => (mode = value as 'study' | 'edit')}
          disabled={value === 'edit' && !editable}
          class={`rounded-md px-3 py-1.5 text-[13px] font-medium transition-colors ${mode === value ? 'bg-accent-soft text-accent-text' : 'text-muted hover:text-fg'}`}
        >
          {label}
        </button>
      {/each}
    </div>
    {#if mode === 'study' && spaced && queue}
      <span class="ml-auto text-xs text-subtle">
        {queue.due_count} due · {queue.cards.length} card{queue.cards.length === 1 ? '' : 's'}
      </span>
    {:else if mode === 'study' && deck.cards.length > 1}
      <Button variant="ghost" size="sm" onclick={shuffle}><Icon name="refresh" class="h-3.5 w-3.5" /> Shuffle</Button>
      <span class="ml-auto text-xs text-subtle">{again.size} to review again</span>
    {/if}
  </div>

  {#if queueError}
    <p class="rounded-lg border border-danger/40 px-3 py-2 text-sm text-danger-text" role="alert">{queueError}</p>
  {/if}

  {#if deck.cards.length === 0}
    <p class="rounded-xl border border-dashed border-line-strong p-6 text-center text-sm text-muted">
      No cards yet. Ask Stacks to make some from your course, or add your own.
    </p>
  {:else if mode === 'study' && queueLoading}
    <p class="text-sm text-muted">Loading the review schedule…</p>
  {:else if mode === 'study' && spaced && studyCards.length === 0}
    <div class="rounded-xl border border-dashed border-line-strong p-6 text-center">
      <p class="text-sm font-medium text-fg">All caught up.</p>
      <p class="mt-1 text-xs text-muted">
        {#if queue && queue.cards.length > 0}
          {dueLabel(queue.cards[0]?.due_at)}.
        {:else}
          Add a card to start reviewing.
        {/if}
      </p>
      {#if queue && queue.cards.length > 0}
        <Button variant="secondary" size="sm" class="mt-3" onclick={() => { reviewAhead = true; position = 0; }}>
          Review ahead
        </Button>
      {/if}
    </div>
  {:else if mode === 'study' && card}
    <button
      type="button"
      onclick={() => (flipped = !flipped)}
      class="relative mx-auto flex aspect-[3/2] w-full max-w-xl flex-col items-center justify-center rounded-2xl border border-line bg-surface p-8 text-center shadow-lift transition-transform hover:-translate-y-0.5"
      aria-label={flipped ? 'Show the front' : 'Show the back'}
    >
      <span class="absolute left-4 top-3 text-[11px] font-semibold uppercase tracking-wider text-subtle">
        {flipped ? 'Back' : 'Front'} · {position + 1}/{total}
      </span>
      {#if spaced && queueCard}
        <span class="absolute right-4 top-3 text-[10px] text-subtle">
          {queueCard.is_new ? 'New' : dueLabel(queueCard.due_at)}
        </span>
      {/if}
      <RichText text={flipped ? card.back : card.front} class={flipped ? 'text-[16px]' : 'font-display text-2xl text-fg'} />
      {#if flipped && card.sources.length > 0}
        <span class="mt-3 flex gap-1">
          {#each card.sources as n (n)}
            <span role="link" tabindex="0" onclick={(e) => { e.stopPropagation(); oncite?.(n); }} onkeydown={(e) => e.key === 'Enter' && oncite?.(n)} class="rounded-md bg-accent-soft px-1.5 font-mono text-[11px] font-semibold text-accent-text">[{n}]</span>
          {/each}
        </span>
      {/if}
    </button>
    {#if spaced}
      <div class="flex flex-wrap items-center justify-center gap-2">
        <Button variant="secondary" onclick={() => void ratePersistent('again')} disabled={reviewBusy}>
          Again
        </Button>
        <Button variant="secondary" onclick={() => void ratePersistent('hard')} disabled={reviewBusy}>
          Hard
        </Button>
        <Button variant="ghost" onclick={() => void ratePersistent('good')} disabled={reviewBusy}>
          Good
        </Button>
        <Button onclick={() => void ratePersistent('easy')} disabled={reviewBusy}>
          Easy
        </Button>
      </div>
      <p class="text-center text-xs text-subtle">
        Again resets the card; Hard, Good and Easy schedule it further out. Reviewing never changes your course scores.
      </p>
    {:else}
      <div class="flex items-center justify-center gap-2">
        <Button variant="secondary" onclick={() => next(false)}>Again <kbd class="ml-1 text-[10px] text-subtle">←</kbd></Button>
        <Button variant="ghost" onclick={() => (flipped = !flipped)}>Flip <kbd class="ml-1 text-[10px] text-subtle">Space</kbd></Button>
        <Button onclick={() => next(true)}>Got it <kbd class="ml-1 text-[10px] opacity-70">→</kbd></Button>
      </div>
    {/if}
  {:else}
    <div class="flex flex-col gap-2">
      {#each deck.cards as item, index (index)}
        <div class="grid gap-2 rounded-xl border border-line bg-surface p-3 shadow-card sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto]">
          <textarea bind:value={item.front} oninput={onchange} rows="2" aria-label="Front" class="rounded-lg border border-line bg-surface px-2.5 py-1.5 text-[13px] font-medium text-fg focus:border-accent focus:outline-none"></textarea>
          <textarea bind:value={item.back} oninput={onchange} rows="2" aria-label="Back" class="rounded-lg border border-line bg-surface px-2.5 py-1.5 text-[13px] text-fg-soft focus:border-accent focus:outline-none"></textarea>
          <button type="button" onclick={() => removeCard(index)} class="self-start rounded-md p-1.5 text-subtle hover:bg-danger-soft hover:text-danger-text" title="Delete card">
            <Icon name="trash" class="h-4 w-4" />
          </button>
        </div>
      {/each}
    </div>
  {/if}
  {#if mode === 'edit'}
    <Button variant="secondary" onclick={addCard} class="self-start"><Icon name="plus" class="h-4 w-4" /> Add card</Button>
  {/if}
</div>

<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { fly } from 'svelte/transition';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { api } from '$lib/api/client';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Spinner from '$lib/components/Spinner.svelte';
  import AssistantExchange from '$lib/components/assistant/AssistantExchange.svelte';
  import type { Navigate } from '$lib/stores/assistant.svelte';
  import { dock } from '$lib/stores/assistantDock.svelte';
  import { HERE_STARTERS, pageContext, STARTERS } from '$lib/utils/assistant';

  const MAX_LENGTH = 2000;
  const chats = dock.chats;
  let panel = $state<HTMLElement | null>(null);
  let input = $state<HTMLTextAreaElement | null>(null);
  let end = $state<HTMLElement | null>(null);
  let message = $state('');
  // The page as the backend names it: the same reading the assistant gets.
  let where = $state('');
  // The student can send a message without the page attached.
  let usePage = $state(true);

  let context = $derived(pageContext(page.route.id, page.params, page.url.searchParams));
  let onCourse = $derived(!!context.course_id);
  let starters = $derived(onCourse ? HERE_STARTERS : STARTERS.slice(0, 3));

  $effect(() => {
    dock.element = panel;
  });

  $effect(() => {
    // A new page: attach it again, and ask what it is called.
    const { selection: _, ...query } = context;
    usePage = true;
    let current = true;
    if (!query.course_id && !query.view) {
      where = '';
      return;
    }
    void api.GET('/assistant/place', { params: { query } }).then(({ data }) => {
      if (current) where = data?.label ?? '';
    });
    return () => {
      current = false;
    };
  });

  $effect(() => {
    // Remember the open chat, so a reload brings it back.
    void chats.activeId;
    dock.save();
  });

  onMount(() => {
    chats.onNavigate = navigateTo;
    return () => {
      if (chats.onNavigate === navigateTo) chats.onNavigate = null;
    };
  });

  /** Follow a page the assistant opened, keeping this panel beside it. A
   * different tab of the page that is already open needs a fresh load
   * (the page reads its tab once), which the saved panel state survives. */
  function navigateTo(target: Navigate) {
    const url = new URL(target.href, location.origin);
    if (url.pathname === location.pathname && url.search !== location.search) {
      dock.save();
      location.assign(url.href);
      return;
    }
    void goto(url.pathname + url.search);
    if (!matchMedia('(min-width: 1024px)').matches) dock.hide();
  }

  async function scrollToEnd() {
    await tick();
    end?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }

  async function send(text: string) {
    const trimmed = text.trim().slice(0, MAX_LENGTH);
    if (!trimmed || chats.sending) return;
    const attached = usePage ? pageContext(page.route.id, page.params, page.url.searchParams, dock.selection) : null;
    const label = usePage ? where : '';
    dock.selection = '';
    void scrollToEnd();
    await chats.send(trimmed, attached, label);
    void scrollToEnd();
  }

  function submit(event: SubmitEvent) {
    event.preventDefault();
    const text = message;
    message = '';
    void tick().then(resize);
    void send(text);
  }

  function onKeydown(event: KeyboardEvent) {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      input?.form?.requestSubmit();
    }
  }

  function onPanelKeydown(event: KeyboardEvent) {
    if (event.key === 'Escape') {
      event.stopPropagation();
      dock.hide();
    }
  }

  function resize() {
    if (!input) return;
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 160)}px`;
  }

  $effect(() => {
    if (!dock.open) return;
    const draft = dock.takeDraft();
    if (!draft) return;
    message = draft;
    void tick().then(() => {
      resize();
      input?.focus();
    });
  });

  export function focus() {
    void tick().then(() => input?.focus());
  }

  $effect(() => {
    if (!chats.threadLoading && chats.turns.length > 0) void scrollToEnd();
  });
</script>

<div
  bind:this={panel}
  class="fixed inset-0 z-40 flex flex-col bg-bg lg:inset-y-0 lg:left-auto lg:right-0 lg:w-[400px] lg:border-l lg:border-line lg:shadow-pop"
  role="dialog"
  aria-modal="false"
  tabindex="-1"
  aria-label="Assistant"
  transition:fly={{ x: 400, duration: 200, opacity: 1 }}
  onkeydown={onPanelKeydown}
>
  <header class="flex h-14 shrink-0 items-center gap-1 border-b border-line px-3">
    <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-accent text-on-accent shadow-card" aria-hidden="true">
      <Icon name="sparkles" class="h-4 w-4" />
    </span>
    <h2 class="ml-1.5 min-w-0 flex-1 truncate text-[14px] font-semibold text-fg">{chats.active?.title || 'Assistant'}</h2>
    <button
      type="button"
      onclick={() => chats.startNew()}
      class="rounded-lg p-1.5 text-muted hover:bg-surface-2 hover:text-fg"
      title="New chat"
      aria-label="New chat"
    >
      <Icon name="square-pen" class="h-4 w-4" />
    </button>
    <a
      href={chats.activeId ? `/assistant?chat=${chats.activeId}` : '/assistant'}
      onclick={() => dock.hide()}
      class="rounded-lg p-1.5 text-muted hover:bg-surface-2 hover:text-fg"
      title="Open in the full Assistant page"
      aria-label="Open in the full Assistant page"
    >
      <Icon name="panel-right" class="h-4 w-4" />
    </a>
    <button
      type="button"
      onclick={() => dock.hide()}
      class="rounded-lg p-1.5 text-muted hover:bg-surface-2 hover:text-fg"
      title="Close (Esc)"
      aria-label="Close the assistant"
    >
      <Icon name="x" class="h-4 w-4" />
    </button>
  </header>

  <div class="min-h-0 flex-1 overflow-y-auto px-4 py-4">
    {#if chats.error}
      <ErrorBanner error={chats.error} />
    {:else if chats.threadLoading || chats.listLoading}
      <div class="flex justify-center py-8"><Spinner /></div>
    {:else if chats.turns.length === 0}
      <div class="flex flex-col gap-3 pt-2">
        <p class="text-[14px] font-medium text-fg">{onCourse ? 'Ask about what you are looking at' : 'Ask about any course'}</p>
        <p class="text-[13px] leading-relaxed text-muted">
          It sees this page and any text you select. It can open things, make study materials and save deadlines, and it asks
          before changing anything you didn't ask for.
        </p>
        <div class="mt-1 flex flex-col gap-1.5">
          {#each starters as starter (starter.text)}
            <button
              type="button"
              onclick={() => send(starter.text)}
              class="flex items-center gap-2 rounded-lg border border-line bg-surface px-3 py-2 text-left text-[13px] text-fg-soft hover:border-accent-line hover:text-fg"
            >
              <Icon name={starter.icon} class="h-3.5 w-3.5 shrink-0 text-subtle" />
              {starter.text}
            </button>
          {/each}
        </div>
      </div>
    {:else}
      <div class="flex flex-col gap-6">
        {#each chats.turns as turn (turn)}
          <AssistantExchange {turn} {chats} compact onretry={() => void scrollToEnd()} />
        {/each}
      </div>
    {/if}
    <div bind:this={end}></div>
  </div>

  <form onsubmit={submit} class="shrink-0 border-t border-line px-3 pb-3 pt-2.5">
    {#if (where && usePage) || dock.selection}
      <div class="mb-2 flex flex-wrap gap-1.5">
        {#if where && usePage}
          <span class="inline-flex max-w-full items-center gap-1 rounded-full bg-surface-2 py-0.5 pl-2 pr-1 text-[11px] text-muted">
            <Icon name="link" class="h-3 w-3 shrink-0" />
            <span class="truncate">{where}</span>
            <button type="button" class="rounded-full p-0.5 hover:bg-surface-3 hover:text-fg" aria-label="Don't send this page" onclick={() => (usePage = false)}>
              <Icon name="x" class="h-3 w-3" />
            </button>
          </span>
        {/if}
        {#if dock.selection}
          <span class="inline-flex max-w-full items-center gap-1 rounded-full bg-accent-soft py-0.5 pl-2 pr-1 text-[11px] text-accent-text">
            <span class="truncate">Selected: “{dock.selection.slice(0, 60)}{dock.selection.length > 60 ? '…' : ''}”</span>
            <button type="button" class="rounded-full p-0.5 hover:bg-surface hover:text-fg" aria-label="Drop the selection" onclick={() => (dock.selection = '')}>
              <Icon name="x" class="h-3 w-3" />
            </button>
          </span>
        {/if}
      </div>
    {/if}
    <label for="dock-message" class="sr-only">Message the assistant</label>
    <div class="flex items-end gap-2 rounded-xl border border-line-strong bg-surface p-1 pl-3 focus-within:border-accent focus-within:ring-3 focus-within:ring-accent/15">
      <textarea
        id="dock-message"
        bind:this={input}
        bind:value={message}
        oninput={resize}
        onkeydown={onKeydown}
        rows="1"
        maxlength={MAX_LENGTH}
        autocomplete="off"
        placeholder={onCourse ? 'Ask about this page…' : 'Ask anything…'}
        class="max-h-[160px] min-w-0 flex-1 resize-none self-center bg-transparent py-1.5 text-[14px] leading-relaxed text-fg placeholder:text-subtle focus:outline-none"
      ></textarea>
      <button
        type="submit"
        disabled={chats.sending || !message.trim()}
        aria-label="Send"
        class="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-accent text-on-accent hover:bg-accent-hover disabled:bg-surface-3 disabled:text-subtle"
      >
        {#if chats.sending}<Spinner />{:else}<Icon name="arrow-up" class="h-4 w-4" strokeWidth={2.25} />{/if}
      </button>
    </div>
    <p class="mt-1.5 px-1 text-[11px] text-subtle">Enter to send · Esc to close · Ctrl J to toggle</p>
  </form>
</div>

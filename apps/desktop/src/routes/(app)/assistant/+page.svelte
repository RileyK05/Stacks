<script lang="ts">
  import { onMount, tick, untrack } from 'svelte';
  import { replaceState } from '$app/navigation';
  import { page } from '$app/state';
  import { placeParam } from '$lib/utils/navigation';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '@stacks/ui/Icon.svelte';
  import Skeleton from '@stacks/ui/Skeleton.svelte';
  import Spinner from '@stacks/ui/Spinner.svelte';
  import { goto } from '$app/navigation';
  import AssistantExchange from '$lib/components/assistant/AssistantExchange.svelte';
  import ComingUp from '$lib/components/assistant/ComingUp.svelte';
  import HowItWorks from '$lib/components/assistant/HowItWorks.svelte';
  import NotesPanel from '$lib/components/assistant/NotesPanel.svelte';
  import { AssistantChats } from '$lib/stores/assistant.svelte';
  import { dock } from '$lib/stores/assistantDock.svelte';
  import { confirmDialog } from '$lib/stores/confirm.svelte';
  import { toast } from '$lib/stores/toast.svelte';
  import { STARTERS } from '$lib/utils/assistant';

  const MAX_LENGTH = 2000;
  const chats = new AssistantChats();
  // A reply that opens a page (a material it made, a file it found) moves
  // there, and the chat carries on in the side panel beside it.
  chats.onNavigate = (target) => {
    void dock.adopt(chats.activeId);
    void goto(target.href);
  };
  let message = $state('');
  let input = $state<HTMLTextAreaElement | null>(null);
  let end = $state<HTMLElement | null>(null);
  let notice = $state('');
  let loadError = $state<unknown>(null);
  let threadFilter = $state('');

  const filteredThreads = $derived(
    chats.threads.filter((thread) =>
      (thread.title || 'New chat').toLowerCase().includes(threadFilter.trim().toLowerCase())
    )
  );

  // Read before anything rewrites the address: the effect below keeps
  // `?chat` in step with the open thread, and none is open until the list
  // has loaded.
  const wanted = placeParam('chat', page.url, page.state);
  // A question handed over once (the library's "Ask"): Back to this
  // entry must not send it again, so sending it clears it from the state too.
  const ask = placeParam('ask', page.url, page.state);
  let ready = $state(false);

  onMount(() => {
    void (async () => {
      try {
        await chats.load();
        if (ask) {
          clearParam('ask');
          void send(ask);
        } else if (wanted && chats.threads.some((t) => t.thread_id === wanted)) {
          await chats.open(wanted);
        }
      } catch (caught) {
        loadError = caught;
      } finally {
        ready = true;
      }
    })();
  });

  // Built from the address as it is now, not from `page.url`: shallow
  // routing leaves `page.url` at the URL this page was opened with, so a
  // removed `ask` would come back on the next write.
  function clearParam(name: string) {
    const url = new URL(location.href);
    url.searchParams.delete(name);
    replaceState(url, { ...page.state, [name]: null });
  }

  $effect(() => {
    // Keep the open chat in the address, so a reload returns to it. The
    // address is read untracked: a navigation to another thread must not
    // re-run this on the way out and write the old thread back over it.
    const id = chats.activeId;
    if (!ready) return;
    untrack(() => {
      const url = new URL(location.href);
      if (id) url.searchParams.set('chat', id);
      else url.searchParams.delete('chat');
      if (location.search !== url.search || page.state.chat !== (id ?? null)) {
        replaceState(url, { ...page.state, chat: id ?? null });
      }
    });
  });

  async function scrollToEnd() {
    await tick();
    end?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }

  async function send(text: string) {
    const trimmed = text.trim().slice(0, MAX_LENGTH);
    if (!trimmed || chats.sending) return;
    void scrollToEnd();
    await chats.send(trimmed);
    void scrollToEnd();
  }

  function submit(event: SubmitEvent) {
    event.preventDefault();
    if (chats.sending) {
      notice = 'Wait for the current reply, then send this one.';
      return;
    }
    notice = '';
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

  function resize() {
    if (!input) return;
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 200)}px`;
  }

  $effect(() => {
    if (!dock.draft) return;
    const draft = dock.takeDraft();
    if (!draft) return;
    message = draft;
    void tick().then(() => {
      resize();
      input?.focus();
    });
  });

  async function removeThread(threadId: string, title: string) {
    const ok = await confirmDialog({
      title: 'Delete this chat?',
      message: `“${title || 'Untitled chat'}” will be deleted. Notes and course chats it started are kept.`,
      confirmLabel: 'Delete',
      danger: true
    });
    if (!ok) return;
    try {
      await chats.remove(threadId);
    } catch {
      toast('Could not delete the chat.', 'error');
    }
  }

  $effect(() => {
    if (!chats.threadLoading && chats.turns.length > 0) void scrollToEnd();
  });
</script>

<svelte:head><title>Assistant · Stacks</title></svelte:head>

<div class="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-[200px_minmax(0,1fr)] xl:grid-cols-[220px_minmax(0,1fr)_300px]">
  <!-- Chats -->
  <aside class="flex flex-col gap-2 lg:sticky lg:top-5 lg:max-h-[calc(100dvh-2.5rem)] lg:self-start">
    <button
      type="button"
      onclick={() => chats.startNew()}
      class="flex items-center gap-2 rounded-lg border border-line bg-surface px-3 py-2 text-[13px] font-semibold text-fg shadow-card hover:border-accent-line"
    >
      <Icon name="square-pen" class="h-4 w-4 text-accent-text" /> New chat
    </button>
    {#if chats.threads.length > 0}
      <div class="relative">
        <Icon name="search" class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-subtle" />
        <label for="assistant-thread-filter" class="sr-only">Find an assistant chat</label>
        <input
          id="assistant-thread-filter"
          bind:value={threadFilter}
          type="text"
          aria-label="Find an assistant chat"
          placeholder="Find a chat…"
          class="h-8 w-full rounded-lg border border-line bg-surface pl-8 pr-2.5 text-[12px] text-fg placeholder:text-subtle focus:border-accent focus:outline-none"
        />
      </div>
    {/if}
    {#if chats.listLoading}
      <Skeleton class="h-8 w-full rounded-lg" />
      <Skeleton class="h-8 w-full rounded-lg" />
    {:else if chats.threads.length === 0}
      <p class="px-1 text-[12px] leading-relaxed text-subtle">Your assistant chats appear here.</p>
    {:else if filteredThreads.length === 0}
      <p class="px-2 py-2 text-[12px] text-muted">No chats match “{threadFilter}”.</p>
    {:else}
      <nav class="flex flex-col gap-0.5 overflow-y-auto" aria-label="Assistant chats">
        {#each filteredThreads as thread (thread.thread_id)}
          {@const active = thread.thread_id === chats.activeId}
          <div class={`group flex items-center rounded-lg ${active ? 'bg-surface shadow-card ring-1 ring-line' : 'hover:bg-surface-2'}`}>
            <button
              type="button"
              class={`min-w-0 flex-1 truncate px-2.5 py-1.5 text-left text-[13px] ${active ? 'font-medium text-fg' : 'text-muted'}`}
              aria-current={active ? 'true' : undefined}
              onclick={() => chats.open(thread.thread_id)}
            >
              {thread.title || 'New chat'}
            </button>
            <button
              type="button"
              class="mr-1 rounded p-1 text-subtle opacity-0 hover:text-danger-text group-hover:opacity-100 focus-visible:opacity-100"
              aria-label={`Delete ${thread.title || 'chat'}`}
              onclick={() => removeThread(thread.thread_id, thread.title)}
            >
              <Icon name="trash" class="h-3.5 w-3.5" />
            </button>
          </div>
        {/each}
      </nav>
    {/if}
  </aside>

  <!-- Conversation -->
  <section class="flex min-w-0 flex-col">
    {#if loadError}
      <ErrorBanner error={loadError} />
    {:else if chats.threadLoading}
      <div class="flex flex-col gap-6 py-2">
        <Skeleton class="ml-auto h-10 w-2/3 rounded-2xl" />
        <Skeleton class="h-28 w-full rounded-2xl" />
      </div>
    {:else if chats.error}
      <ErrorBanner error={chats.error} />
    {:else if chats.turns.length === 0}
      <div class="flex flex-col items-center rounded-2xl border border-line bg-surface px-6 py-10 text-center shadow-card sm:px-10 sm:py-12">
        <span class="flex h-12 w-12 items-center justify-center rounded-2xl bg-accent-soft text-accent-text ring-1 ring-accent-line/50">
          <Icon name="sparkles" class="h-6 w-6" />
        </span>
        <h1 class="mt-5 font-display text-2xl font-medium tracking-tight text-fg">Your study assistant</h1>
        <p class="mt-2 max-w-lg text-[15px] leading-relaxed text-muted">
          One place to talk across all your courses. It knows your deadlines and how your practice is going, searches your
          material, plans your week, and hands course questions to that course's tutor, with citations.
        </p>
        <div class="mt-8 grid w-full gap-2.5 sm:grid-cols-2 xl:grid-cols-3">
          {#each STARTERS as starter (starter.text)}
            <button
              type="button"
              onclick={() => send(starter.text)}
              class="group flex flex-col items-start gap-1.5 rounded-xl border border-line bg-bg/60 p-3.5 text-left transition-all hover:-translate-y-px hover:border-accent-line hover:bg-surface hover:shadow-card"
            >
              <Icon name={starter.icon} class="h-4 w-4 text-subtle group-hover:text-accent-text" />
              <span class="text-[13px] font-medium leading-snug text-fg-soft">{starter.text}</span>
              <span class="text-xs text-subtle">{starter.hint}</span>
            </button>
          {/each}
        </div>
      </div>
    {:else}
      <div class="flex flex-col gap-8">
        {#each chats.turns as turn (turn)}
          <AssistantExchange {turn} {chats} onretry={() => void scrollToEnd()} />
        {/each}
      </div>
    {/if}
    <div bind:this={end}></div>

    <form onsubmit={submit} class="sticky bottom-0 z-10 mt-6 bg-gradient-to-t from-bg from-60% to-transparent pb-4 pt-4">
      {#if notice}<p role="status" class="mb-2 text-sm text-muted">{notice}</p>{/if}
      <label for="assistant-message" class="sr-only">Message</label>
      <div class="flex items-end gap-2 rounded-2xl border border-line-strong bg-surface p-1.5 pl-4 shadow-lift transition-[border-color,box-shadow] focus-within:border-accent focus-within:ring-3 focus-within:ring-accent/15">
        <textarea
          id="assistant-message"
          bind:this={input}
          bind:value={message}
          oninput={resize}
          onkeydown={onKeydown}
          rows="1"
          maxlength={MAX_LENGTH}
          autocomplete="off"
          placeholder="Ask about any course, your deadlines, or what to study next…"
          class="max-h-[200px] min-w-0 flex-1 resize-none self-center bg-transparent py-2 text-[15px] leading-relaxed text-fg placeholder:text-subtle focus:outline-none"
        ></textarea>
        <button
          type="submit"
          disabled={chats.sending || !message.trim()}
          aria-label="Send"
          class="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-accent text-on-accent transition-all hover:bg-accent-hover disabled:bg-surface-3 disabled:text-subtle"
        >
          {#if chats.sending}<Spinner />{:else}<Icon name="arrow-up" class="h-[18px] w-[18px]" strokeWidth={2.25} />{/if}
        </button>
      </div>
      <p class="mt-2 px-1 text-center text-xs text-subtle">
        Course facts are cited from your files · every reply shows the tools it used · Enter to send
      </p>
    </form>
  </section>

  <!-- What it knows -->
  <aside class="flex flex-col gap-4 lg:col-span-2 xl:col-span-1 xl:sticky xl:top-5 xl:self-start">
    <ComingUp onask={send} />
    <NotesPanel {chats} />
    <HowItWorks {chats} />
  </aside>
</div>

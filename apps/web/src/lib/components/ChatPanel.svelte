<script lang="ts">
  import { onMount, tick } from 'svelte';
  import Button from '@stacks/ui/Button.svelte';
  import EmptyState from '@stacks/ui/EmptyState.svelte';
  import Icon from '@stacks/ui/Icon.svelte';
  import Spinner from '@stacks/ui/Spinner.svelte';
  import { autoGrowTextarea } from '@stacks/ui/autoGrowTextarea';
  import { timeAgo } from '@stacks/ui/format';
  import RichText from '@stacks/content/RichText.svelte';
  import { api, type Schemas } from '$lib/api';
  import ProblemNotice from '$lib/components/ProblemNotice.svelte';
  import { problemFrom, type Problem } from '$lib/errors';

  // Grounded chat: every answer comes from this course's files and cites
  // them. On web the account's plan picks the model; a 402 means the
  // week's credits (or the email confirmation) stand in the way.

  let { courseId }: { courseId: string } = $props();

  type Summary = Schemas['ConversationSummaryView'];
  type Message = Schemas['MessageView'];
  type Citation = Schemas['CitationView'];

  let chats = $state<Summary[] | null>(null);
  let openId = $state<string | null>(null);
  let messages = $state<Message[]>([]);
  let citations = $state<Record<string, Citation[]>>({});
  let question = $state('');
  let asking = $state(false);
  let problem = $state<Problem | null>(null);
  let thread: HTMLElement | undefined = $state();

  async function loadChats() {
    try {
      const { data } = await api.GET('/courses/{course_id}/conversations', { params: { path: { course_id: courseId } } });
      chats = data ?? [];
      if (!openId && chats.length > 0) await open(chats[0].conversation_id);
    } catch (err) {
      problem = problemFrom(err);
      chats ??= [];
    }
  }

  async function open(conversationId: string) {
    openId = conversationId;
    problem = null;
    try {
      const { data } = await api.GET('/courses/{course_id}/conversations/{conversation_id}', {
        params: { path: { course_id: courseId, conversation_id: conversationId } }
      });
      messages = data?.messages ?? [];
      await Promise.all(messages.map(loadCitations));
      await scrollDown();
    } catch (err) {
      problem = problemFrom(err);
    }
  }

  async function loadCitations(message: Message) {
    const trace = message.answer?.trace_id;
    if (!trace || citations[message.message_id]) return;
    try {
      const { data } = await api.GET('/courses/{course_id}/traces/{trace_id}/citations', {
        params: { path: { course_id: courseId, trace_id: trace } }
      });
      citations[message.message_id] = data ?? [];
    } catch {
      // The answer still reads fine without its source list.
    }
  }

  async function newChat(): Promise<string | null> {
    try {
      const { data } = await api.POST('/courses/{course_id}/conversations', {
        params: { path: { course_id: courseId } },
        body: { title: '' }
      });
      if (!data) return null;
      chats = [data, ...(chats ?? [])];
      openId = data.conversation_id;
      messages = [];
      return data.conversation_id;
    } catch (err) {
      problem = problemFrom(err);
      return null;
    }
  }

  async function ask(event?: SubmitEvent) {
    event?.preventDefault();
    const text = question.trim();
    if (!text || asking) return;
    asking = true;
    problem = null;
    try {
      const conversationId = openId ?? (await newChat());
      if (!conversationId) return;
      const { data } = await api.POST('/courses/{course_id}/conversations/{conversation_id}/messages', {
        params: { path: { course_id: courseId, conversation_id: conversationId } },
        body: { question: text, bigger_model: false }
      });
      if (data) {
        messages = [...messages, data.question, data.reply];
        question = '';
        chats = (chats ?? []).map((c) => (c.conversation_id === conversationId ? data.conversation : c));
        await loadCitations(data.reply);
        await scrollDown();
      }
    } catch (err) {
      problem = problemFrom(err);
    } finally {
      asking = false;
    }
  }

  async function scrollDown() {
    await tick();
    thread?.scrollTo({ top: thread.scrollHeight });
  }

  function onKey(event: KeyboardEvent) {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      void ask();
    }
  }

  onMount(loadChats);
</script>

<div class="grid gap-4 md:grid-cols-[14rem_1fr]">
  <aside class="space-y-2" aria-label="Chats">
    <Button variant="secondary" size="sm" class="w-full" onclick={newChat}>
      <Icon name="plus" class="h-4 w-4" /> New chat
    </Button>
    {#if chats === null}
      <div class="flex justify-center py-4"><Spinner /></div>
    {:else}
      <ul class="space-y-0.5">
        {#each chats as chat (chat.conversation_id)}
          <li>
            <button
              class="w-full truncate rounded-lg px-2.5 py-1.5 text-left text-sm {openId === chat.conversation_id
                ? 'bg-accent-soft text-accent-text'
                : 'text-fg-soft hover:bg-surface-2'}"
              onclick={() => open(chat.conversation_id)}
            >
              {chat.title || 'New chat'}
              <span class="block text-xs text-subtle">{timeAgo(chat.updated_at)}</span>
            </button>
          </li>
        {/each}
      </ul>
    {/if}
  </aside>

  <section class="flex min-h-[28rem] flex-col rounded-xl border border-line bg-surface" aria-label="Conversation">
    <div bind:this={thread} class="flex-1 space-y-5 overflow-y-auto p-4" style="max-height: 60vh">
      {#if messages.length === 0}
        <EmptyState title="Ask about this course" message="Answers come only from this course’s files, with the pages they came from." icon="message-square" />
      {/if}
      {#each messages as message (message.message_id)}
        {#if message.role === 'user'}
          <div class="ml-auto max-w-[85%] rounded-2xl bg-accent-soft px-4 py-2.5 text-sm text-fg whitespace-pre-wrap">{message.text}</div>
        {:else}
          {@const sources = citations[message.message_id] ?? []}
          <div class="max-w-[95%]">
            <RichText text={message.text} {sources} />
            {#if message.no_match}
              <p class="mt-2 text-xs text-muted">Nothing in this course’s files answers that yet.</p>
            {/if}
            {#if sources.length > 0}
              <ol class="mt-3 space-y-1 border-t border-line pt-2 text-xs text-muted" aria-label="Sources">
                {#each sources as source (source.chunk_id + source.marker)}
                  <li><span class="font-medium text-fg-soft">[{source.marker}]</span> {source.filename}{source.label ? `, ${source.label}` : ''}</li>
                {/each}
              </ol>
            {/if}
          </div>
        {/if}
      {/each}
      {#if asking}<div class="flex items-center gap-2 text-sm text-muted"><Spinner /> Reading your files…</div>{/if}
    </div>
    <form class="space-y-2 border-t border-line p-3" onsubmit={ask}>
      <ProblemNotice {problem} />
      <div class="flex items-end gap-2">
        <textarea
          use:autoGrowTextarea={question}
          class="max-h-40 min-h-10 flex-1 resize-none rounded-xl border border-line bg-bg px-3 py-2 text-sm text-fg placeholder:text-subtle focus:border-accent focus:outline-none"
          placeholder="Ask a question about this course"
          maxlength={2000}
          rows={1}
          bind:value={question}
          onkeydown={onKey}
        ></textarea>
        <Button type="submit" loading={asking} disabled={!question.trim()} aria-label="Send">
          <Icon name="arrow-up" class="h-4 w-4" />
        </Button>
      </div>
    </form>
  </section>
</div>

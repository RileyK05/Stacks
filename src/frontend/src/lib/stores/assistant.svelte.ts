import { api } from '$lib/api/client';
import { ApiError } from '$lib/api/errors';
import type { components } from '$lib/api/schema';
import { chatEvents } from '$lib/stores/chat.svelte';

export type ThreadSummary = components['schemas']['ThreadSummaryView'];
export type ThreadMessage = components['schemas']['ThreadMessageView'];
export type AssistantNote = components['schemas']['NoteView'];
export type Capabilities = components['schemas']['CapabilitiesView'];
type ThreadTurn = components['schemas']['ThreadTurnView'];
type Citation = components['schemas']['CitationView'];

type AssistantEvent =
  | { event: 'phase'; phase: string }
  | { event: 'step'; text: string; tool?: string }
  | { event: 'preview'; text: string }
  | { event: 'done'; turn: ThreadTurn }
  | { event: 'error'; status: number; detail: string };

/** One message and its reply as the Assistant page shows them. */
export interface AssistantTurn {
  question: string;
  reply: ThreadMessage | null;
  /** What it is doing now, while the reply is coming. */
  activity: string[];
  stopped: boolean;
  error: unknown;
  showSteps: boolean;
  /** A course tutor's citations, loaded when the reply came from one. */
  tutorCitations: Citation[];
}

function emptyTurn(question: string): AssistantTurn {
  return { question, reply: null, activity: [], stopped: false, error: null, showSteps: false, tutorCitations: [] };
}

function turnsFrom(messages: ThreadMessage[]): AssistantTurn[] {
  const turns: AssistantTurn[] = [];
  for (const message of messages) {
    if (message.role === 'user') turns.push(emptyTurn(message.text));
    else if (turns.length > 0) turns[turns.length - 1].reply = message;
  }
  for (const turn of turns) if (!turn.reply) turn.error = new Error('This message never got a reply.');
  return turns;
}

/** The assistant's chats and its notebook. A new chat is a draft until its
 * first message, so "New chat" never leaves empty chats behind. */
export class AssistantChats {
  threads = $state<ThreadSummary[]>([]);
  activeId = $state<string | null>(null);
  turns = $state<AssistantTurn[]>([]);
  notes = $state<AssistantNote[]>([]);
  capabilities = $state<Capabilities | null>(null);
  listLoading = $state(true);
  threadLoading = $state(false);
  error = $state<unknown>(null);
  private openRequest = 0;
  private creating: Promise<string> | null = null;
  private requests = new Map<AssistantTurn, AbortController>();

  get sending(): boolean {
    return this.turns.some((turn) => turn.reply === null && !turn.error && !turn.stopped);
  }

  active = $derived(this.threads.find((t) => t.thread_id === this.activeId) ?? null);

  async load(): Promise<void> {
    this.listLoading = true;
    try {
      const [threads, notes, capabilities] = await Promise.all([
        api.GET('/assistant/threads'),
        api.GET('/assistant/notes'),
        api.GET('/assistant/capabilities')
      ]);
      if (threads.error || !threads.data) throw threads.error ?? new Error('unexpected empty response');
      this.threads = threads.data;
      this.notes = notes.data ?? [];
      this.capabilities = capabilities.data ?? null;
    } finally {
      this.listLoading = false;
    }
  }

  async refreshNotes(): Promise<void> {
    const { data } = await api.GET('/assistant/notes');
    if (data) this.notes = data;
  }

  startNew(): void {
    this.openRequest += 1;
    this.creating = null;
    this.activeId = null;
    this.turns = [];
    this.error = null;
    this.threadLoading = false;
  }

  async open(threadId: string): Promise<void> {
    if (this.activeId === threadId && this.turns.length > 0) return;
    const request = ++this.openRequest;
    this.creating = null;
    this.activeId = threadId;
    this.turns = [];
    this.error = null;
    this.threadLoading = true;
    try {
      const { data, error } = await api.GET('/assistant/threads/{thread_id}', {
        params: { path: { thread_id: threadId } }
      });
      if (error || !data) throw error ?? new Error('unexpected empty response');
      if (this.openRequest !== request) return;
      this.turns = turnsFrom(data.messages);
    } catch (caught) {
      if (this.openRequest === request) this.error = caught;
    } finally {
      if (this.openRequest === request) this.threadLoading = false;
    }
  }

  private ensureThread(): Promise<string> {
    if (this.activeId) return Promise.resolve(this.activeId);
    if (this.creating) return this.creating;
    const view = this.openRequest;
    const creating = (async () => {
      const { data, error } = await api.POST('/assistant/threads', { body: { title: '' } });
      if (error || !data) throw error ?? new Error('unexpected empty response');
      this.upsert(data);
      if (this.openRequest === view) this.activeId = data.thread_id;
      return data.thread_id;
    })();
    this.creating = creating;
    creating.catch(() => undefined).finally(() => {
      if (this.creating === creating) this.creating = null;
    });
    return creating;
  }

  private upsert(summary: ThreadSummary): void {
    const rest = this.threads.filter((t) => t.thread_id !== summary.thread_id);
    this.threads = [summary, ...rest].sort((a, b) => (a.updated_at < b.updated_at ? 1 : a.updated_at > b.updated_at ? -1 : 0));
  }

  async send(text: string): Promise<AssistantTurn> {
    this.error = null;
    this.turns = [...this.turns, emptyTurn(text)];
    return this.run(this.turns[this.turns.length - 1]);
  }

  async retry(turn: AssistantTurn): Promise<AssistantTurn | null> {
    if (turn.reply !== null || (!turn.error && !turn.stopped) || !this.turns.includes(turn)) return null;
    turn.error = null;
    turn.stopped = false;
    turn.activity = [];
    return this.run(turn);
  }

  stop(turn: AssistantTurn): void {
    const controller = this.requests.get(turn);
    if (!controller || turn.reply !== null) return;
    turn.activity = [...turn.activity, 'Stopping…'];
    controller.abort();
  }

  private async run(turn: AssistantTurn): Promise<AssistantTurn> {
    const controller = new AbortController();
    this.requests.set(turn, controller);
    turn.activity = ['Getting ready…'];
    try {
      const threadId = await this.ensureThread();
      controller.signal.throwIfAborted();
      const { data, error } = await api.POST('/assistant/threads/{thread_id}/messages/stream', {
        params: { path: { thread_id: threadId } },
        body: { text: turn.question, bigger_model: false },
        parseAs: 'stream',
        signal: controller.signal
      });
      if (error || !data) throw error ?? new Error('The reply stream was empty.');
      let result: ThreadTurn | null = null;
      for await (const update of chatEvents<AssistantEvent>(data)) {
        if (update.event === 'step' && turn.activity.at(-1) !== update.text) {
          turn.activity = [...turn.activity, update.text];
        }
        if (update.event === 'error') throw new ApiError(update.status, update.detail);
        if (update.event === 'done') result = update.turn;
      }
      if (!result) throw new Error('The reply stream ended before the reply was saved.');
      turn.reply = result.reply;
      this.upsert(result.thread);
      if ((result.reply.changes ?? []).length > 0) void this.refreshNotes();
      if (result.reply.tutor?.trace_id) void this.loadTutorCitations(turn);
    } catch (caught) {
      if (controller.signal.aborted) turn.stopped = true;
      else turn.error = caught;
    } finally {
      if (this.requests.get(turn) === controller) this.requests.delete(turn);
    }
    return turn;
  }

  async loadTutorCitations(turn: AssistantTurn): Promise<void> {
    const tutor = turn.reply?.tutor;
    if (!tutor?.trace_id || turn.tutorCitations.length > 0) return;
    const { data } = await api.GET('/courses/{course_id}/traces/{trace_id}/citations', {
      params: { path: { course_id: tutor.course_id, trace_id: tutor.trace_id } }
    });
    if (data) turn.tutorCitations = data;
  }

  async rename(threadId: string, title: string): Promise<void> {
    const { data, error } = await api.PATCH('/assistant/threads/{thread_id}', {
      params: { path: { thread_id: threadId } },
      body: { title }
    });
    if (error || !data) throw error ?? new Error('unexpected empty response');
    this.threads = this.threads.map((t) => (t.thread_id === data.thread_id ? data : t));
  }

  async remove(threadId: string): Promise<void> {
    const { error } = await api.DELETE('/assistant/threads/{thread_id}', { params: { path: { thread_id: threadId } } });
    if (error) throw error;
    this.threads = this.threads.filter((t) => t.thread_id !== threadId);
    if (this.activeId === threadId) this.startNew();
  }

  async addNote(text: string): Promise<void> {
    const { data, error } = await api.POST('/assistant/notes', { body: { text } });
    if (error || !data) throw error ?? new Error('unexpected empty response');
    await this.refreshNotes();
  }

  async editNote(noteId: string, text: string): Promise<void> {
    const { data, error } = await api.PATCH('/assistant/notes/{note_id}', {
      params: { path: { note_id: noteId } },
      body: { text }
    });
    if (error || !data) throw error ?? new Error('unexpected empty response');
    this.notes = this.notes.map((n) => (n.note_id === noteId ? data : n));
  }

  async deleteNote(noteId: string): Promise<void> {
    const { error } = await api.DELETE('/assistant/notes/{note_id}', { params: { path: { note_id: noteId } } });
    if (error) throw error;
    this.notes = this.notes.filter((n) => n.note_id !== noteId);
  }
}

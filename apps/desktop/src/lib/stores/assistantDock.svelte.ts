import { AssistantChats } from '$lib/stores/assistant.svelte';

const STORAGE_KEY = 'stacks.assistantDock';

interface Saved {
  open: boolean;
  threadId: string | null;
}

function readSaved(): Saved {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    const parsed = raw ? (JSON.parse(raw) as Partial<Saved>) : {};
    return { open: parsed.open === true, threadId: typeof parsed.threadId === 'string' ? parsed.threadId : null };
  } catch {
    return { open: false, threadId: null };
  }
}

/** The assistant panel that opens beside any page (Ctrl+J). One instance
 * for the whole app, so it keeps its chat while you move between pages,
 * and it is remembered for the session, so a full reload (which opening a
 * different tab of the same page needs) brings it back as it was. */
class AssistantDock {
  open = $state(false);
  readonly chats = new AssistantChats();
  /** A question handed over by the command palette; the panel fills its box. */
  draft = $state('');
  /** Text selected on the page, kept while focus is in the panel. */
  selection = $state('');
  /** The panel element, so a selection inside it is not "the page's". */
  element: HTMLElement | null = null;
  private loaded: Promise<void> | null = null;

  restore(): void {
    const saved = readSaved();
    if (!saved.open) return;
    void this.show(saved.threadId);
  }

  /** Open the panel with a question in the box, not sent. */
  async ask(text: string): Promise<void> {
    this.draft = text;
    await this.show();
  }

  takeDraft(): string {
    const value = this.draft;
    this.draft = '';
    return value;
  }

  async show(threadId: string | null = null): Promise<void> {
    this.open = true;
    this.loaded ??= this.chats.load().catch((caught) => {
      this.loaded = null;
      this.chats.error = caught;
    });
    await this.loaded;
    if (threadId && this.chats.threads.some((t) => t.thread_id === threadId)) await this.chats.open(threadId);
    this.save();
  }

  hide(): void {
    this.open = false;
    this.save();
  }

  toggle(): void {
    if (this.open) this.hide();
    else void this.show();
  }

  /** Continue a chat from the full Assistant page beside what it opened. */
  async adopt(threadId: string | null): Promise<void> {
    this.loaded = null;
    await this.show(threadId);
  }

  save(): void {
    try {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ open: this.open, threadId: this.chats.activeId }));
    } catch {
      // Storage off (private window): the panel just starts closed next time.
    }
  }

  /** Keep the page's selected text. A selection that collapses because
   * focus moved into the panel is not "deselecting": the student is about
   * to ask about it. Clicking elsewhere on the page clears it. */
  trackSelection(): void {
    const picked = window.getSelection();
    const inPanel = (node: Node | null) => !!node && !!this.element?.contains(node);
    if (picked && !picked.isCollapsed && !inPanel(picked.anchorNode)) {
      const text = picked.toString().trim();
      if (text) this.selection = text.slice(0, 4000);
      return;
    }
    if (!inPanel(document.activeElement)) this.selection = '';
  }
}

export const dock = new AssistantDock();

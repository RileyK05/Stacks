<script lang="ts">
  import Icon from '$lib/components/Icon.svelte';
  import type { AssistantChats } from '$lib/stores/assistant.svelte';
  import { toast } from '$lib/stores/toast.svelte';

  let { chats }: { chats: AssistantChats } = $props();

  let draft = $state('');
  let editing = $state<string | null>(null);
  let editText = $state('');
  let saving = $state(false);
  const LIMIT = 240;

  async function add(event: SubmitEvent) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || saving) return;
    saving = true;
    try {
      await chats.addNote(text);
      draft = '';
    } catch {
      toast('Could not save the note.', 'error');
    } finally {
      saving = false;
    }
  }

  async function save(noteId: string) {
    const text = editText.trim();
    if (!text) return;
    try {
      await chats.editNote(noteId, text);
      editing = null;
    } catch {
      toast('Could not save the note.', 'error');
    }
  }

  async function remove(noteId: string) {
    try {
      await chats.deleteNote(noteId);
    } catch {
      toast('Could not delete the note.', 'error');
    }
  }
</script>

<section class="rounded-2xl border border-line bg-surface p-4 shadow-card">
  <h2 class="flex items-center gap-2 text-[13px] font-semibold text-fg">
    <Icon name="pin" class="h-4 w-4 text-accent-text" /> What I remember
  </h2>
  <p class="mt-1 text-xs leading-relaxed text-muted">
    Read at the start of every chat. Tell me a goal or how you like to learn, or add one here.
  </p>

  {#if chats.notes.length === 0}
    <p class="mt-3 rounded-lg bg-surface-2 px-3 py-2 text-xs text-subtle">Nothing yet.</p>
  {:else}
    <ul class="mt-3 flex flex-col gap-1.5">
      {#each chats.notes as note (note.note_id)}
        <li class="group rounded-lg bg-surface-2 px-3 py-2 text-[13px] text-fg-soft">
          {#if editing === note.note_id}
            <form onsubmit={(e) => { e.preventDefault(); void save(note.note_id); }} class="flex flex-col gap-1.5">
              <textarea
                bind:value={editText}
                maxlength={LIMIT}
                rows="2"
                class="w-full resize-none rounded-md border border-line-strong bg-surface px-2 py-1 text-[13px] text-fg focus:border-accent focus:outline-none"
              ></textarea>
              <div class="flex justify-end gap-2 text-xs">
                <button type="button" class="text-muted hover:text-fg" onclick={() => (editing = null)}>Cancel</button>
                <button type="submit" class="font-medium text-accent-text">Save</button>
              </div>
            </form>
          {:else}
            <div class="flex items-start gap-2">
              <span class="min-w-0 flex-1 [overflow-wrap:anywhere]">
                {note.text}
                {#if note.course_name}<span class="ml-1 text-xs text-subtle">· {note.course_name}</span>{/if}
              </span>
              <span class="flex shrink-0 gap-0.5 opacity-0 transition-opacity group-focus-within:opacity-100 group-hover:opacity-100">
                <button type="button" class="rounded p-1 text-subtle hover:bg-surface-3 hover:text-fg" aria-label="Edit note" onclick={() => { editing = note.note_id; editText = note.text; }}>
                  <Icon name="pencil" class="h-3.5 w-3.5" />
                </button>
                <button type="button" class="rounded p-1 text-subtle hover:bg-surface-3 hover:text-danger-text" aria-label="Delete note" onclick={() => remove(note.note_id)}>
                  <Icon name="trash" class="h-3.5 w-3.5" />
                </button>
              </span>
            </div>
            <p class="mt-0.5 text-[11px] text-subtle">{note.origin === 'student' ? 'Added by you' : 'Saved by the assistant'}</p>
          {/if}
        </li>
      {/each}
    </ul>
  {/if}

  <form onsubmit={add} class="mt-3 flex gap-1.5">
    <label for="note-draft" class="sr-only">New note</label>
    <input
      id="note-draft"
      bind:value={draft}
      maxlength={LIMIT}
      placeholder="e.g. Aiming for an A in Physics"
      class="min-w-0 flex-1 rounded-lg border border-line bg-bg px-2.5 py-1.5 text-[13px] text-fg placeholder:text-subtle focus:border-accent focus:outline-none"
    />
    <button
      type="submit"
      disabled={!draft.trim() || saving}
      class="rounded-lg bg-accent-soft px-2.5 text-xs font-semibold text-accent-text hover:bg-accent-soft/75 disabled:opacity-50"
      aria-label="Add note"
    >
      <Icon name="plus" class="h-4 w-4" />
    </button>
  </form>
</section>

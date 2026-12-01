<script lang="ts">
  import { fade, scale } from 'svelte/transition';
  import Icon from '@stacks/ui/Icon.svelte';
  import { shortcutsHelp } from '$lib/stores/shortcuts.svelte';

  // A browser already owns many key combinations, so the web app keeps to
  // a few that browsers leave alone and lists them here.
  const mac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform);
  const mod = mac ? '⌘' : 'Ctrl';

  const groups: { title: string; rows: { keys: string[]; what: string }[] }[] = [
    {
      title: 'Anywhere',
      rows: [
        { keys: [mod, 'K'], what: 'Search your library and run commands' },
        { keys: [mod, 'J'], what: 'Open or close the assistant beside the page' },
        { keys: ['?'], what: 'Show this list' },
        { keys: ['Esc'], what: 'Close a dialog, the palette or this list' }
      ]
    },
    {
      title: 'Chat',
      rows: [
        { keys: ['Enter'], what: 'Send your question' },
        { keys: ['Shift', 'Enter'], what: 'Start a new line' }
      ]
    },
    {
      title: 'Flashcards',
      rows: [
        { keys: ['Space'], what: 'Flip the card' },
        { keys: ['←', '→'], what: 'Move between cards in a practice deck' }
      ]
    }
  ];

  function focusSheet(node: HTMLElement) {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    node.focus();
    return {
      destroy() {
        if (previous?.isConnected) previous.focus();
      }
    };
  }
</script>

<svelte:window onkeydown={(event) => shortcutsHelp.open && event.key === 'Escape' && shortcutsHelp.hide()} />

{#if shortcutsHelp.open}
  <div
    class="fixed inset-0 z-50 flex items-center justify-center bg-black/35 p-4 backdrop-blur-[2px]"
    role="presentation"
    transition:fade={{ duration: 150 }}
    onclick={(event) => event.target === event.currentTarget && shortcutsHelp.hide()}
  >
    <div
      class="w-full max-w-lg rounded-2xl border border-line bg-surface p-6 shadow-pop outline-none"
      role="dialog"
      aria-modal="true"
      aria-labelledby="shortcuts-title"
      tabindex="-1"
      use:focusSheet
      transition:scale={{ start: 0.96, duration: 160 }}
    >
      <div class="flex items-center justify-between gap-4">
        <h2 id="shortcuts-title" class="font-display text-lg font-medium tracking-tight text-fg">Keyboard shortcuts</h2>
        <button
          type="button"
          class="rounded-lg p-1.5 text-muted hover:bg-surface-2 hover:text-fg"
          aria-label="Close"
          onclick={() => shortcutsHelp.hide()}
        >
          <Icon name="x" class="h-4 w-4" />
        </button>
      </div>
      <div class="mt-4 flex flex-col gap-5">
        {#each groups as group (group.title)}
          <section>
            <h3 class="text-[10px] font-semibold uppercase tracking-[0.13em] text-subtle">{group.title}</h3>
            <dl class="mt-2 flex flex-col gap-1.5">
              {#each group.rows as row (row.what)}
                <div class="flex items-center justify-between gap-4 text-sm">
                  <dt class="text-fg-soft">{row.what}</dt>
                  <dd class="flex shrink-0 items-center gap-1">
                    {#each row.keys as key (key)}
                      <kbd class="min-w-6 rounded border border-line bg-surface-2 px-1.5 py-0.5 text-center font-sans text-[11px] text-muted">{key}</kbd>
                    {/each}
                  </dd>
                </div>
              {/each}
            </dl>
          </section>
        {/each}
      </div>
    </div>
  </div>
{/if}

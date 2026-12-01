<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { fade, fly } from 'svelte/transition';
  import { afterNavigate } from '$app/navigation';
  import { page } from '$app/state';
  import { reopensPage } from '$lib/utils/navigation';
  import CommandPalette from '$lib/components/CommandPalette.svelte';
  import ShortcutsHelp from '$lib/components/ShortcutsHelp.svelte';
  import Icon, { type IconName } from '@stacks/ui/Icon.svelte';
  import Monogram from '@stacks/ui/Monogram.svelte';
  import Spinner from '@stacks/ui/Spinner.svelte';
  import AssistantDock from '$lib/components/assistant/AssistantDock.svelte';
  import VerifyEmailBanner from '$lib/components/VerifyEmailBanner.svelte';
  import { currentAccount, loadAccount, signOut } from '$lib/account.svelte';
  import { status } from '$lib/errors';
  import { dock } from '$lib/stores/assistantDock.svelte';
  import { commandPalette } from '$lib/stores/command.svelte';
  import { recentCourses } from '$lib/stores/recentCourses.svelte';
  import { cleanOrphanedRecovery } from '$lib/stores/recoveryCleanup';
  import { shortcutsHelp } from '$lib/stores/shortcuts.svelte';
  import { currentTheme, toggleTheme } from '$lib/stores/theme.svelte';

  let { children } = $props();

  // Pages read their place (tab, chat, passage) once, so a navigation to
  // another place in the open page (a palette hit for another tab of the
  // open course, Back between chats) re-creates the page. Its own
  // replaceState calls don't count (`$lib/utils/navigation`).
  let visit = $state(0);
  afterNavigate((navigation) => {
    if (reopensPage(navigation)) visit += 1;
  });

  let failure = $state<string | null>(null);
  const me = $derived(currentAccount());

  // The course page hosts chats + conversation + workspace, which needs
  // room: there the sidebar narrows to an icon rail and the page uses the
  // full width. Every other page keeps the reading width.
  let wide = $derived(
    (page.route.id?.startsWith('/(app)/courses/[id]') || page.route.id === '/(app)/assistant') ?? false
  );
  let drawerOpen = $state(false);
  let signingOut = $state(false);
  // The full Assistant page is the assistant; everywhere else it is a panel.
  let onAssistantPage = $derived(page.route.id === '/(app)/assistant');
  let docked = $derived(dock.open && !onAssistantPage);
  let dockPanel = $state<{ focus: () => void } | null>(null);

  onMount(() => {
    void (async () => {
      try {
        await loadAccount();
        dock.restore();
        void cleanOrphanedRecovery().catch(() => {});
      } catch (err) {
        // A missing session already sent the page to sign in.
        if (status(err) !== 401) failure = err instanceof Error ? err.message : String(err);
      }
    })();
    // `selectionchange` alone can miss the end of a multi-click selection,
    // so the end of a drag or a shift+arrow also reads it.
    const track = () => dock.trackSelection();
    const events = ['selectionchange', 'mouseup', 'keyup'] as const;
    for (const name of events) document.addEventListener(name, track);
    return () => {
      for (const name of events) document.removeEventListener(name, track);
    };
  });

  async function askStacks(): Promise<void> {
    drawerOpen = false;
    commandPalette.hide();
    if (onAssistantPage) {
      document.getElementById('assistant-message')?.focus();
      return;
    }
    if (dock.open) {
      dock.hide();
      return;
    }
    await dock.show();
    await tick();
    dockPanel?.focus();
  }

  function typing(target: EventTarget | null): boolean {
    if (!(target instanceof HTMLElement)) return false;
    return target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName);
  }

  function onKeydown(event: KeyboardEvent): void {
    if (!me) return;
    if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey) {
      if (event.key.toLowerCase() === 'k') {
        event.preventDefault();
        commandPalette.toggle();
        return;
      }
      if (event.key.toLowerCase() === 'j') {
        event.preventDefault();
        void askStacks();
      }
      return;
    }
    if (event.key === '?' && !event.ctrlKey && !event.metaKey && !event.altKey && !typing(event.target)) {
      event.preventDefault();
      shortcutsHelp.toggle();
    }
  }

  async function leave(): Promise<void> {
    if (signingOut) return;
    signingOut = true;
    await signOut();
  }

  const navItems: { href: string; label: string; icon: IconName }[] = [
    { href: '/assistant', label: 'Assistant', icon: 'sparkles' },
    { href: '/', label: 'My courses', icon: 'book' },
    { href: '/today', label: 'Today', icon: 'calendar-check' },
    { href: '/trash', label: 'Trash', icon: 'trash' },
    { href: '/account', label: 'Account', icon: 'user' }
  ];

  function isActive(href: string): boolean {
    const path = page.url.pathname;
    // A course page lives under "My courses" in the nav.
    if (href === '/') return path === '/' || path.startsWith('/courses/');
    return path === href || path.startsWith(`${href}/`);
  }

  $effect(() => {
    // Close the mobile drawer whenever the route changes.
    void page.url.pathname;
    drawerOpen = false;
    commandPalette.hide();
  });
</script>

{#snippet brand(compact = false)}
  <a href="/" class="flex items-center gap-2.5" title={compact ? 'Stacks' : undefined}>
    <span
      class="flex h-8 w-8 shrink-0 items-center justify-center rounded-[10px] bg-accent text-on-accent shadow-card"
    >
      <Icon name="book" class="h-[18px] w-[18px]" />
    </span>
    {#if !compact}
      <span class="font-display text-[17px] font-semibold tracking-tight text-fg">Stacks</span>
    {/if}
  </a>
{/snippet}

{#snippet sidebar(compact = false)}
  <div class={`flex h-full flex-col py-5 ${compact ? 'items-center px-2' : 'px-3'}`}>
    <div class={compact ? '' : 'px-2'}>{@render brand(compact)}</div>

    <button
      type="button"
      onclick={() => commandPalette.show()}
      title={compact ? 'Search your library (Ctrl K)' : undefined}
      aria-label={compact ? 'Search your library' : undefined}
      class={`mt-7 flex min-h-10 items-center rounded-lg border border-line bg-surface text-[13px] font-medium text-muted shadow-card transition-colors hover:border-line-strong hover:text-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent ${
        compact ? 'w-10 justify-center' : 'gap-2 px-2.5'
      }`}
    >
      <Icon name="search" class="h-4 w-4 text-subtle" />
      {#if !compact}
        Search
        <kbd class="ml-auto rounded border border-line bg-surface-2 px-1 font-sans text-[10px] text-subtle">Ctrl K</kbd>
      {/if}
    </button>

    <button
      type="button"
      onclick={askStacks}
      title={compact ? 'Ask Stacks (Ctrl J)' : undefined}
      aria-label={compact ? 'Ask Stacks' : undefined}
      aria-pressed={docked}
      class={`mt-2 flex min-h-10 items-center rounded-lg bg-accent-soft text-[13px] font-semibold text-accent-text transition-colors hover:bg-accent-soft/75 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent ${compact ? 'w-10 justify-center' : 'gap-2 px-2.5'}`}
    >
      <Icon name="sparkles" class="h-4 w-4" />
      {#if !compact}
        Ask Stacks
        <kbd class="ml-auto rounded border border-accent-line/60 bg-surface/60 px-1 font-sans text-[10px] text-accent-text/80">Ctrl J</kbd>
      {/if}
    </button>

    <nav class={`mt-5 flex flex-col gap-0.5 ${compact ? 'items-center' : ''}`} aria-label="Main">
      {#each navItems as item (item.href)}
        {@const active = isActive(item.href)}
        <a
          href={item.href}
          aria-current={active ? 'page' : undefined}
          aria-label={compact ? item.label : undefined}
          title={compact ? item.label : undefined}
          class={`group flex items-center rounded-lg text-sm font-medium transition-colors ${
            compact ? 'h-10 w-10 justify-center' : 'gap-3 px-2.5 py-2'
          } ${
            active
              ? 'bg-surface text-fg shadow-card ring-1 ring-line'
              : 'text-muted hover:bg-surface-2 hover:text-fg'
          }`}
        >
          <Icon
            name={item.icon}
            class={`h-[18px] w-[18px] ${active ? 'text-accent-text' : 'text-subtle group-hover:text-muted'}`}
          />
          {#if !compact}{item.label}{/if}
        </a>
      {/each}
    </nav>

    {#if recentCourses.items.length > 0}
      <div class={`mt-6 min-h-0 overflow-y-auto ${compact ? 'w-10' : ''}`}>
        {#if !compact}
          <p class="px-2 pb-1.5 text-[10px] font-semibold uppercase tracking-[0.13em] text-subtle">Recently opened</p>
        {/if}
        <div class="flex flex-col gap-0.5">
          {#each recentCourses.items as course (course.id)}
            {@const activeCourse = page.url.pathname === `/courses/${course.id}`}
            <a
              href={`/courses/${course.id}`}
              title={course.name}
              aria-label={compact ? course.name : undefined}
              aria-current={activeCourse ? 'page' : undefined}
              class={`group flex items-center rounded-lg text-[13px] transition-colors ${
                compact ? 'h-9 w-10 justify-center' : 'gap-2 px-1.5 py-1'
              } ${
                activeCourse
                  ? 'bg-surface text-fg shadow-card ring-1 ring-line'
                  : 'text-muted hover:bg-surface-2 hover:text-fg'
              }`}
            >
              {#if compact}
                <Monogram name={course.name} size="sm" />
              {:else}
                <span class="flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-surface-2 text-[10px] font-semibold text-muted ring-1 ring-line" aria-hidden="true">
                  {course.name.trim().slice(0, 1).toUpperCase()}
                </span>
                <span class="truncate">{course.name}</span>
              {/if}
            </a>
          {/each}
        </div>
      </div>
    {/if}

    <div class={`mt-auto flex flex-col gap-1 border-t border-line pt-3 ${compact ? 'w-10 items-center' : ''}`}>
      {#if !compact && me}
        <p class="truncate px-2.5 pb-1 text-[12px] text-subtle" title={me.email}>{me.email}</p>
      {/if}
      <button
        type="button"
        onclick={() => shortcutsHelp.show()}
        title={compact ? 'Keyboard shortcuts (?)' : undefined}
        aria-label={compact ? 'Keyboard shortcuts' : undefined}
        class={`flex min-h-9 items-center rounded-lg text-[13px] font-medium text-muted transition-colors hover:bg-surface-2 hover:text-fg ${
          compact ? 'w-10 justify-center' : 'gap-2 px-2.5'
        }`}
      >
        <Icon name="keyboard" class="h-4 w-4 text-subtle" />
        {#if !compact}Shortcuts{/if}
      </button>
      <button
        type="button"
        onclick={toggleTheme}
        title={compact ? (currentTheme() === 'dark' ? 'Light mode' : 'Dark mode') : undefined}
        class={`flex min-h-9 items-center rounded-lg text-[13px] font-medium text-muted transition-colors hover:bg-surface-2 hover:text-fg ${
          compact ? 'w-10 justify-center' : 'gap-2 px-2.5'
        }`}
        aria-label={currentTheme() === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
      >
        <Icon name={currentTheme() === 'dark' ? 'sun' : 'moon'} class="h-4 w-4" />
        {#if !compact}{currentTheme() === 'dark' ? 'Light mode' : 'Dark mode'}{/if}
      </button>
      <button
        type="button"
        onclick={leave}
        disabled={signingOut}
        title={compact ? 'Sign out' : undefined}
        aria-label={compact ? 'Sign out' : undefined}
        class={`flex min-h-9 items-center rounded-lg text-[13px] font-medium text-muted transition-colors hover:bg-surface-2 hover:text-fg disabled:cursor-wait disabled:opacity-60 ${
          compact ? 'w-10 justify-center' : 'gap-2 px-2.5'
        }`}
      >
        <Icon name="log-out" class="h-4 w-4 text-subtle" />
        {#if !compact}{signingOut ? 'Signing out…' : 'Sign out'}{/if}
      </button>
    </div>
  </div>
{/snippet}

{#if failure}
  <main class="flex min-h-screen items-center justify-center bg-bg px-6">
    <div class="max-w-md text-center">
      <h1 class="font-display text-2xl font-semibold text-fg">Stacks can’t be reached</h1>
      <p class="mt-3 text-sm text-muted">{failure}</p>
      <button class="mt-6 text-sm font-medium text-accent-text hover:underline" onclick={() => location.reload()}>Try again</button>
    </div>
  </main>
{:else if !me}
  <main class="flex min-h-screen items-center justify-center bg-bg"><Spinner /></main>
{:else}
  <div
    class={`min-h-dvh lg:grid ${wide ? 'lg:grid-cols-[64px_minmax(0,1fr)]' : 'lg:grid-cols-[252px_minmax(0,1fr)]'}`}
  >
    <aside class="sticky top-0 hidden h-dvh border-r border-line bg-surface-2/40 lg:block">
      {@render sidebar(wide)}
    </aside>

    <header
      class="sticky top-0 z-30 flex h-14 items-center justify-between border-b border-line bg-bg/85 px-4 backdrop-blur-md lg:hidden"
    >
      {@render brand()}
      <div class="flex items-center gap-1">
        <button
          type="button"
          onclick={() => commandPalette.show()}
          class="rounded-lg p-2 text-muted transition-colors hover:bg-surface-2 hover:text-fg"
          aria-label="Search your library"
        >
          <Icon name="search" class="h-5 w-5" />
        </button>
        <button
          type="button"
          onclick={() => (drawerOpen = true)}
          class="-mr-1.5 rounded-lg p-2 text-muted transition-colors hover:bg-surface-2 hover:text-fg"
          aria-label="Open menu"
          aria-expanded={drawerOpen}
        >
          <Icon name="menu" class="h-5 w-5" />
        </button>
      </div>
    </header>

    {#if drawerOpen}
      <div
        class="fixed inset-0 z-40 bg-black/35 backdrop-blur-[2px] lg:hidden"
        role="presentation"
        transition:fade={{ duration: 150 }}
        onclick={() => (drawerOpen = false)}
      ></div>
      <aside
        class="fixed inset-y-0 left-0 z-50 w-72 max-w-[85vw] border-r border-line bg-bg shadow-pop lg:hidden"
        transition:fly={{ x: -288, duration: 220, opacity: 1 }}
      >
        <button
          type="button"
          onclick={() => (drawerOpen = false)}
          class="absolute right-3 top-4 rounded-lg p-1.5 text-muted hover:bg-surface-2 hover:text-fg"
          aria-label="Close menu"
        >
          <Icon name="x" class="h-5 w-5" />
        </button>
        {@render sidebar()}
      </aside>
    {/if}

    <main class={`min-w-0 transition-[padding] duration-200 ${docked ? 'lg:pr-[400px]' : ''}`}>
      {#if !me.email_verified}<VerifyEmailBanner email={me.email} />{/if}
      <div
        class={`mx-auto px-4 pb-16 ${wide ? 'max-w-[1680px] pt-5 sm:px-6' : 'max-w-5xl pt-6 sm:px-8 sm:pt-10'}`}
      >
        <!-- Re-create the page when its address changes (path, or a navigation
             to another query), so state from one course never leaks into another. -->
        {#key `${page.url.pathname}#${visit}`}
          {@render children()}
        {/key}
      </div>
    </main>

    {#if docked}
      <AssistantDock bind:this={dockPanel} />
    {/if}

    {#if !docked && !onAssistantPage}
      <button
        type="button"
        onclick={askStacks}
        class="fixed bottom-5 right-5 z-30 flex h-12 w-12 items-center justify-center rounded-2xl bg-accent text-on-accent shadow-pop transition-transform hover:-translate-y-0.5 hover:bg-accent-hover lg:hidden"
        aria-label="Ask Stacks"
      >
        <Icon name="sparkles" class="h-5 w-5" />
      </button>
    {/if}
  </div>

  <CommandPalette />
  <ShortcutsHelp />
{/if}

<svelte:window onkeydown={onKeydown} />

<script lang="ts">
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { onMount } from 'svelte';
  import Icon from '@stacks/ui/Icon.svelte';
  import Spinner from '@stacks/ui/Spinner.svelte';
  import { auth } from '$lib/api';
  import { currentAccount, forgetAccount, loadAccount } from '$lib/account.svelte';
  import { status } from '$lib/errors';
  import { currentTheme, toggleTheme } from '$lib/theme.svelte';

  let { children } = $props();
  let failure = $state<string | null>(null);
  const me = $derived(currentAccount());

  onMount(async () => {
    try {
      await loadAccount();
    } catch (err) {
      // A missing session already sent the page to sign in.
      if (status(err) !== 401) failure = err instanceof Error ? err.message : String(err);
    }
  });

  async function signOut() {
    try {
      await auth.POST('/logout');
    } finally {
      forgetAccount();
      await goto('/login', { replaceState: true });
    }
  }

  const nav = [
    { href: '/', label: 'Courses', icon: 'library' },
    { href: '/search', label: 'Search', icon: 'search' },
    { href: '/account', label: 'Account', icon: 'user' }
  ] as const;

  function active(href: string): boolean {
    return href === '/' ? page.url.pathname === '/' || page.url.pathname.startsWith('/courses') : page.url.pathname.startsWith(href);
  }
</script>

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
  <div class="min-h-screen bg-bg">
    <header class="sticky top-0 z-20 border-b border-line bg-surface/90 backdrop-blur">
      <div class="mx-auto flex h-14 max-w-6xl items-center gap-2 px-4">
        <a href="/" class="mr-3 font-display text-lg font-semibold tracking-tight text-fg">Stacks</a>
        <nav class="flex items-center gap-1" aria-label="Main">
          {#each nav as item (item.href)}
            <a
              href={item.href}
              aria-current={active(item.href) ? 'page' : undefined}
              aria-label={item.label}
              class="flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-sm font-medium transition-colors {active(item.href)
                ? 'bg-accent-soft text-accent-text'
                : 'text-muted hover:bg-surface-2 hover:text-fg'}"
            >
              <Icon name={item.icon} class="h-4 w-4" />
              <span class="hidden sm:inline">{item.label}</span>
            </a>
          {/each}
        </nav>
        <div class="ml-auto flex items-center gap-1">
          <span class="hidden max-w-48 truncate text-xs text-subtle md:inline">{me.email}</span>
          <button
            class="rounded-lg p-2 text-muted hover:bg-surface-2 hover:text-fg"
            aria-label={currentTheme() === 'dark' ? 'Light theme' : 'Dark theme'}
            onclick={toggleTheme}
          >
            <Icon name={currentTheme() === 'dark' ? 'sun' : 'moon'} class="h-4 w-4" />
          </button>
          <button class="rounded-lg px-2.5 py-1.5 text-sm text-muted hover:bg-surface-2 hover:text-fg" onclick={signOut}>
            Sign out
          </button>
        </div>
      </div>
    </header>
    {#if !me.email_verified}
      <div class="border-b border-warning/40 bg-warning-soft">
        <p class="mx-auto max-w-6xl px-4 py-2 text-sm text-warning-text">
          Confirm your email to start using Stacks credits. The link is in your inbox.
        </p>
      </div>
    {/if}
    <main class="mx-auto max-w-6xl px-4 py-8">
      {@render children()}
    </main>
  </div>
{/if}

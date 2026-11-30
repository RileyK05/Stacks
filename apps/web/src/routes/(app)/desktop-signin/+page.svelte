<script lang="ts">
  import { page } from '$app/state';
  import Button from '@stacks/ui/Button.svelte';
  import Icon from '@stacks/ui/Icon.svelte';
  import { auth } from '$lib/api';
  import { currentAccount } from '$lib/account.svelte';
  import { isLoopbackRedirect } from '$lib/loopback';

  // The desktop app opened this page to sign in (PKCE with a loopback
  // redirect, RFC 8252). Approving sends this browser back to the app on
  // this computer with a one-time code; the code is useless without the
  // secret the app kept. The server checks the redirect too.

  const challenge = page.url.searchParams.get('challenge') ?? '';
  const redirectUri = page.url.searchParams.get('redirect_uri') ?? '';
  const returnState = page.url.searchParams.get('state') ?? '';
  const valid = /^[A-Za-z0-9_-]{43,128}$/.test(challenge) && returnState.length > 0 && isLoopbackRedirect(redirectUri);
  const me = $derived(currentAccount());

  let busy = $state(false);
  let error = $state<string | null>(null);
  let done = $state(false);

  async function approve() {
    if (busy || !valid) return;
    busy = true;
    error = null;
    try {
      const { data } = await auth.POST('/desktop/authorize', {
        body: { code_challenge: challenge, redirect_uri: redirectUri }
      });
      const target = new URL(redirectUri);
      target.searchParams.set('code', data!.code);
      target.searchParams.set('state', returnState);
      done = true;
      location.assign(target.toString());
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    } finally {
      busy = false;
    }
  }
</script>

<svelte:head><title>Sign in the desktop app · Stacks</title></svelte:head>

<div class="mx-auto mt-8 max-w-md rounded-2xl border border-line bg-surface p-6 sm:p-8">
  {#if !valid}
    <h1 class="font-display text-xl font-semibold text-fg">This link isn’t complete</h1>
    <p class="mt-3 text-sm text-muted">Start signing in from the Stacks app on your computer.</p>
  {:else if done}
    <h1 class="font-display text-xl font-semibold text-fg">Back to the app</h1>
    <p class="mt-3 text-sm text-muted">Stacks on your computer is finishing the sign-in. You can close this tab.</p>
  {:else}
    <div class="flex items-center gap-3">
      <span class="rounded-xl bg-accent-soft p-2 text-accent-text"><Icon name="cpu" class="h-5 w-5" /></span>
      <h1 class="font-display text-xl font-semibold text-fg">Sign in the desktop app?</h1>
    </div>
    <p class="mt-4 text-sm text-muted">
      Stacks on this computer will be signed in as <span class="font-medium text-fg">{me?.email}</span>. It can then
      sync the courses you choose and use your plan’s credits.
    </p>
    <p class="mt-2 text-xs text-subtle">Only continue if you just started signing in from the app.</p>
    {#if error}<p role="alert" class="mt-3 text-sm text-danger-text">{error}</p>{/if}
    <div class="mt-6 flex gap-2">
      <Button onclick={approve} loading={busy}>Sign in the app</Button>
      <Button variant="ghost" onclick={() => (location.href = '/')}>Cancel</Button>
    </div>
  {/if}
</div>

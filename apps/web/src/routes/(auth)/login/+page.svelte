<script lang="ts">
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import Button from '@stacks/ui/Button.svelte';
  import TextInput from '@stacks/ui/TextInput.svelte';
  import { auth } from '$lib/api';
  import { status } from '$lib/errors';
  import { safeNext } from '$lib/next';

  let email = $state('');
  let password = $state('');
  let busy = $state(false);
  let error = $state<string | null>(null);

  async function signIn(event: SubmitEvent) {
    event.preventDefault();
    if (busy) return;
    busy = true;
    error = null;
    try {
      await auth.POST('/login', { body: { email, password, client: 'web' } });
      await goto(safeNext(page.url.searchParams.get('next')), { replaceState: true });
    } catch (err) {
      const code = status(err);
      error =
        code === 401
          ? 'That email and password don’t match an account.'
          : code === 429
            ? 'Too many tries. Wait a few minutes, then try again.'
            : err instanceof Error
              ? err.message
              : String(err);
      password = '';
    } finally {
      busy = false;
    }
  }
</script>

<svelte:head><title>Sign in · Stacks</title></svelte:head>

<h1 class="font-display text-xl font-semibold text-fg">Sign in</h1>
<form class="mt-5 space-y-4" onsubmit={signIn}>
  <TextInput label="Email" type="email" autocomplete="email" required bind:value={email} />
  <TextInput label="Password" type="password" autocomplete="current-password" required bind:value={password} />
  {#if error}<p role="alert" class="text-sm text-danger-text">{error}</p>{/if}
  <Button type="submit" class="w-full" loading={busy}>Sign in</Button>
</form>
<div class="mt-5 flex justify-between text-sm">
  <a class="text-accent-text hover:underline" href="/register">Create an account</a>
  <a class="text-muted hover:text-fg hover:underline" href="/forgot-password">Forgot password?</a>
</div>

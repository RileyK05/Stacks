<script lang="ts">
  import { onMount } from 'svelte';
  import Button from '@stacks/ui/Button.svelte';
  import TextInput from '@stacks/ui/TextInput.svelte';
  import { auth } from '$lib/api';
  import { takeToken } from '$lib/token';

  const MIN_LENGTH = 12;

  let token = $state<string | null>(null);
  let password = $state('');
  let busy = $state(false);
  let done = $state(false);
  let error = $state<string | null>(null);

  onMount(() => {
    token = takeToken();
    if (!token) error = 'This link is missing its code. Open the link from the email again.';
  });

  async function reset(event: SubmitEvent) {
    event.preventDefault();
    if (busy || !token) return;
    if (password.length < MIN_LENGTH) {
      error = `Use at least ${MIN_LENGTH} characters.`;
      return;
    }
    busy = true;
    error = null;
    try {
      await auth.POST('/password-reset/confirm', { body: { token, password } });
      done = true;
      password = '';
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    } finally {
      busy = false;
    }
  }
</script>

<svelte:head><title>Choose a new password · Stacks</title></svelte:head>

{#if done}
  <h1 class="font-display text-xl font-semibold text-fg">Password changed</h1>
  <p class="mt-3 text-sm text-muted">Every device was signed out. Sign in with the new password.</p>
  <a class="mt-5 inline-block text-sm font-medium text-accent-text hover:underline" href="/login">Sign in</a>
{:else}
  <h1 class="font-display text-xl font-semibold text-fg">Choose a new password</h1>
  <form class="mt-5 space-y-4" onsubmit={reset}>
    <TextInput
      label="New password"
      type="password"
      autocomplete="new-password"
      hint={`At least ${MIN_LENGTH} characters.`}
      required
      disabled={!token}
      bind:value={password}
    />
    {#if error}<p role="alert" class="text-sm text-danger-text">{error}</p>{/if}
    <Button type="submit" class="w-full" loading={busy} disabled={!token}>Change password</Button>
  </form>
{/if}

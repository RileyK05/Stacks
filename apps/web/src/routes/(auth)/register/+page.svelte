<script lang="ts">
  import Button from '@stacks/ui/Button.svelte';
  import TextInput from '@stacks/ui/TextInput.svelte';
  import { auth } from '$lib/api';

  // The server's rule (configs/auth.toml): at least 12 characters.
  const MIN_LENGTH = 12;

  let email = $state('');
  let password = $state('');
  let busy = $state(false);
  let error = $state<string | null>(null);
  let sent = $state(false);

  async function register(event: SubmitEvent) {
    event.preventDefault();
    if (busy) return;
    if (password.length < MIN_LENGTH) {
      error = `Use at least ${MIN_LENGTH} characters. A few unrelated words work well.`;
      return;
    }
    busy = true;
    error = null;
    try {
      await auth.POST('/register', { body: { email, password } });
      sent = true;
      password = '';
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    } finally {
      busy = false;
    }
  }
</script>

<svelte:head><title>Create an account · Stacks</title></svelte:head>

{#if sent}
  <h1 class="font-display text-xl font-semibold text-fg">Check your email</h1>
  <p class="mt-3 text-sm text-muted">
    If <span class="font-medium text-fg">{email}</span> can get an account, a confirmation link is on its way.
    Open it to start using Stacks credits.
  </p>
  <a class="mt-5 inline-block text-sm font-medium text-accent-text hover:underline" href="/login">Back to sign in</a>
{:else}
  <h1 class="font-display text-xl font-semibold text-fg">Create an account</h1>
  <form class="mt-5 space-y-4" onsubmit={register}>
    <TextInput label="Email" type="email" autocomplete="email" required bind:value={email} />
    <TextInput
      label="Password"
      type="password"
      autocomplete="new-password"
      hint={`At least ${MIN_LENGTH} characters.`}
      minlength={MIN_LENGTH}
      required
      bind:value={password}
    />
    {#if error}<p role="alert" class="text-sm text-danger-text">{error}</p>{/if}
    <Button type="submit" class="w-full" loading={busy}>Create account</Button>
  </form>
  <p class="mt-5 text-sm text-muted">
    Already have one? <a class="text-accent-text hover:underline" href="/login">Sign in</a>
  </p>
{/if}

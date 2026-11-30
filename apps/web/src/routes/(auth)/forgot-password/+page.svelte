<script lang="ts">
  import Button from '@stacks/ui/Button.svelte';
  import TextInput from '@stacks/ui/TextInput.svelte';
  import { auth } from '$lib/api';

  let email = $state('');
  let busy = $state(false);
  let sent = $state(false);
  let error = $state<string | null>(null);

  async function send(event: SubmitEvent) {
    event.preventDefault();
    if (busy) return;
    busy = true;
    error = null;
    try {
      await auth.POST('/password-reset/request', { body: { email } });
      sent = true;
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    } finally {
      busy = false;
    }
  }
</script>

<svelte:head><title>Reset password · Stacks</title></svelte:head>

<h1 class="font-display text-xl font-semibold text-fg">Reset your password</h1>
{#if sent}
  <!-- The same answer whether or not the email has an account. -->
  <p class="mt-3 text-sm text-muted">If that email has an account, a reset link is on its way. It works for an hour.</p>
{:else}
  <form class="mt-5 space-y-4" onsubmit={send}>
    <TextInput label="Email" type="email" autocomplete="email" required bind:value={email} />
    {#if error}<p role="alert" class="text-sm text-danger-text">{error}</p>{/if}
    <Button type="submit" class="w-full" loading={busy}>Send reset link</Button>
  </form>
{/if}
<a class="mt-5 inline-block text-sm text-accent-text hover:underline" href="/login">Back to sign in</a>

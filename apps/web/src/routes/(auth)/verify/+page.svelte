<script lang="ts">
  import { onMount } from 'svelte';
  import Spinner from '@stacks/ui/Spinner.svelte';
  import { auth } from '$lib/api';
  import { takeToken } from '$lib/token';

  let phase = $state<'working' | 'done' | 'failed'>('working');
  let error = $state('');

  onMount(async () => {
    const token = takeToken();
    if (!token) {
      phase = 'failed';
      error = 'This link is missing its code. Open the link from the email again.';
      return;
    }
    try {
      await auth.POST('/verify', { body: { token } });
      phase = 'done';
    } catch (err) {
      phase = 'failed';
      error = err instanceof Error ? err.message : String(err);
    }
  });
</script>

<svelte:head><title>Confirm email · Stacks</title></svelte:head>

{#if phase === 'working'}
  <div class="flex items-center gap-3 text-sm text-muted"><Spinner /> Confirming your email…</div>
{:else if phase === 'done'}
  <h1 class="font-display text-xl font-semibold text-fg">Email confirmed</h1>
  <p class="mt-3 text-sm text-muted">Your account is ready, and your Stacks credits are on.</p>
  <a class="mt-5 inline-block text-sm font-medium text-accent-text hover:underline" href="/">Go to my courses</a>
{:else}
  <h1 class="font-display text-xl font-semibold text-fg">That link didn’t work</h1>
  <p role="alert" class="mt-3 text-sm text-danger-text">{error}</p>
  <p class="mt-3 text-sm text-muted">Links expire after 48 hours and work once.</p>
  <a class="mt-5 inline-block text-sm font-medium text-accent-text hover:underline" href="/login">Back to sign in</a>
{/if}

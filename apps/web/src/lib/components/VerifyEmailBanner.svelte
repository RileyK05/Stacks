<script lang="ts">
  import { auth } from '$lib/api';
  import { status } from '$lib/errors';
  import { loadAccount } from '$lib/account.svelte';

  // Stacks credits start once the email is confirmed. The first link
  // expires and mail gets lost, so the account can ask for a new one.
  let { email }: { email: string } = $props();

  let sending = $state(false);
  let note = $state<{ tone: 'ok' | 'problem'; text: string } | null>(null);

  async function resend() {
    if (sending) return;
    sending = true;
    note = null;
    try {
      await auth.POST('/verification/resend');
      note = { tone: 'ok', text: `Sent. The newest email to ${email} has the link that works.` };
    } catch (err) {
      if (status(err) === 409) {
        // Confirmed in another tab: reload who is signed in and the banner goes.
        await loadAccount().catch(() => undefined);
        return;
      }
      note = { tone: 'problem', text: err instanceof Error ? err.message : 'Could not send the email. Try again.' };
    } finally {
      sending = false;
    }
  }
</script>

<div class="border-b border-warning/40 bg-warning-soft">
  <div class="mx-auto flex max-w-5xl flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2 text-sm text-warning-text sm:px-8">
    <p class="min-w-0">Confirm your email to start using Stacks credits. The link is in your inbox.</p>
    <button
      type="button"
      class="font-medium underline underline-offset-2 hover:no-underline disabled:cursor-wait disabled:opacity-60"
      disabled={sending}
      onclick={resend}
    >
      {sending ? 'Sending…' : 'Send it again'}
    </button>
    {#if note}
      <p class={`w-full text-[13px] ${note.tone === 'ok' ? '' : 'font-medium'}`} role="status">{note.text}</p>
    {/if}
  </div>
</div>

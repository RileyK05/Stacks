<script lang="ts">
  import { ApiError } from '@stacks/api-client/errors';
  import Icon from '@stacks/ui/Icon.svelte';
  import ProblemNotice from '$lib/components/ProblemNotice.svelte';
  import { describeLimit } from '$lib/limits';

  // One banner for every failed request. A plan limit (credits, storage,
  // rate) is explained as one, with the way to act on it; anything else
  // shows the server's reason.

  interface Props {
    error: unknown;
  }

  let { error }: Props = $props();

  function describe(value: unknown): string {
    if (value instanceof Error) return value.message || 'something went wrong';
    if (typeof value === 'string' && value.trim()) return value;
    if (typeof value === 'object' && value !== null) {
      const record = value as Record<string, unknown>;
      for (const key of ['detail', 'message']) {
        if (typeof record[key] === 'string' && record[key]) return record[key] as string;
      }
    }
    return 'something went wrong';
  }

  let apiError = $derived(error instanceof ApiError ? error : null);
  let message = $derived(describe(error));
  let limit = $derived(apiError ? describeLimit({ status: apiError.status, message: apiError.message }) : null);
  // A rejected own key or an upstream model failure is fixed on the Account page.
  let accountHint = $derived(
    apiError !== null &&
      limit === null &&
      (apiError.kind === 'unavailable' || (apiError.kind === 'unknown' && [400, 502, 504].includes(apiError.status)))
  );
  let tone = $derived<'refusal' | 'busy' | 'error'>(
    apiError?.kind === 'not_found' ? 'refusal'
      : apiError?.kind === 'unavailable' || apiError?.kind === 'network' ? 'busy'
      : 'error'
  );
  let styles = $derived(
    tone === 'refusal'
      ? 'bg-warning-soft text-warning-text border-warning/30'
      : tone === 'busy'
        ? 'bg-info-soft text-info-text border-info/25'
        : 'bg-danger-soft text-danger-text border-danger/25'
  );
  let icon = $derived(
    tone === 'refusal' ? ('info' as const) : tone === 'busy' ? ('refresh' as const) : ('alert-circle' as const)
  );
</script>

{#if limit}
  <ProblemNotice problem={{ limit, message }} />
{:else}
  <div class={`rounded-xl border px-4 py-3 text-sm ${styles}`} role="alert">
    <div class="flex items-start gap-3">
      <Icon name={icon} class="mt-0.5 h-4 w-4 shrink-0" />
      <div class="min-w-0 flex-1">
        <p class="whitespace-pre-line font-medium [overflow-wrap:anywhere]">{message}</p>
        {#if tone === 'refusal'}
          <p class="mt-1 opacity-85">
            It may have been deleted or moved. Go back to My courses and open it again.
          </p>
        {/if}
        {#if apiError?.kind === 'network'}
          <p class="mt-1 opacity-85">
            Stacks can’t be reached right now. Check your connection, then try again.
          </p>
        {/if}
        {#if accountHint}
          <p class="mt-1 opacity-85">
            If you added your own key, check it on your
            <a href="/account" class="font-medium underline underline-offset-2">Account</a> page.
          </p>
        {/if}
      </div>
    </div>
  </div>
{/if}

<script lang="ts">
  import { goto } from '$app/navigation';
  import { onMount } from 'svelte';
  import Badge from '@stacks/ui/Badge.svelte';
  import Button from '@stacks/ui/Button.svelte';
  import Card from '@stacks/ui/Card.svelte';
  import PageHeader from '@stacks/ui/PageHeader.svelte';
  import TextInput from '@stacks/ui/TextInput.svelte';
  import { formatBytes, timeAgo } from '@stacks/ui/format';
  import { humanize } from '@stacks/ui/labels';
  import { api, auth, type Schemas } from '$lib/api';
  import { currentAccount, forgetAccount } from '$lib/account.svelte';
  import ProblemNotice from '$lib/components/ProblemNotice.svelte';
  import UsageMeter from '$lib/components/UsageMeter.svelte';
  import { problemFrom, type Problem } from '$lib/errors';

  const me = $derived(currentAccount());
  let usage = $state<Schemas['AccountUsageView'] | null>(null);
  let providers = $state<Schemas['KeyProvider'][]>([]);
  let keys = $state<Schemas['KeyView'][]>([]);
  let drafts = $state<Record<string, string>>({});
  let savingKey = $state<string | null>(null);
  let problem = $state<Problem | null>(null);

  let current = $state('');
  let next = $state('');
  let changing = $state(false);
  let passwordError = $state<string | null>(null);

  const tokens = (n: number) => `${new Intl.NumberFormat().format(n)} tokens`;

  async function load() {
    try {
      const [u, p, k] = await Promise.all([
        api.GET('/account/usage'),
        api.GET('/account/keys/providers'),
        api.GET('/account/keys')
      ]);
      usage = u.data ?? null;
      providers = p.data ?? [];
      keys = k.data ?? [];
      // Each key field binds to a draft, so every provider needs one first.
      drafts = Object.fromEntries(providers.map((item) => [item.preset, '']));
    } catch (err) {
      problem = problemFrom(err);
    }
  }

  function keyFor(preset: string) {
    return keys.find((k) => k.preset === preset) ?? null;
  }

  async function saveKey(preset: string) {
    const secret = (drafts[preset] ?? '').trim();
    if (!secret || savingKey) return;
    savingKey = preset;
    problem = null;
    try {
      const { data } = await api.PUT('/account/keys/{preset}', { params: { path: { preset } }, body: { key: secret } });
      if (data) keys = [...keys.filter((k) => k.preset !== preset), data];
      drafts[preset] = '';
    } catch (err) {
      problem = problemFrom(err);
    } finally {
      savingKey = null;
    }
  }

  async function removeKey(preset: string) {
    if (!confirm('Remove this key? Answers go back to using Stacks credits.')) return;
    try {
      await api.DELETE('/account/keys/{preset}', { params: { path: { preset } } });
      keys = keys.filter((k) => k.preset !== preset);
    } catch (err) {
      problem = problemFrom(err);
    }
  }

  async function changePassword(event: SubmitEvent) {
    event.preventDefault();
    if (changing) return;
    if (next.length < 12) {
      passwordError = 'Use at least 12 characters.';
      return;
    }
    changing = true;
    passwordError = null;
    try {
      await auth.POST('/password', { body: { current, new: next } });
      // Changing the password signs out every session, this one included.
      forgetAccount();
      await goto('/login', { replaceState: true });
    } catch (err) {
      passwordError = err instanceof Error ? err.message : String(err);
    } finally {
      current = '';
      next = '';
      changing = false;
    }
  }

  onMount(load);
</script>

<svelte:head><title>Account · Stacks</title></svelte:head>

<PageHeader title="Account" description="Your plan, what it has used this week, and your own keys." />

<div class="mt-6 grid max-w-4xl gap-5 lg:grid-cols-2">
  {#if problem}<div class="lg:col-span-2"><ProblemNotice {problem} /></div>{/if}

  <Card title="Profile">
    {#if me}
      <dl class="space-y-2 text-sm">
        <div class="flex justify-between gap-4"><dt class="text-muted">Email</dt><dd class="truncate text-fg">{me.email}</dd></div>
        <div class="flex justify-between gap-4">
          <dt class="text-muted">Email confirmed</dt>
          <dd>
            {#if me.email_verified}<Badge tone="success" dot>Confirmed</Badge>{:else}<Badge tone="warning" dot>Check your inbox</Badge>{/if}
          </dd>
        </div>
        <div class="flex justify-between gap-4"><dt class="text-muted">Plan</dt><dd class="text-fg">{humanize(me.tier)}</dd></div>
      </dl>
    {/if}
  </Card>

  <Card title="This week" description={usage ? `Since ${new Date(usage.week_start).toLocaleDateString()}. Credits renew every Monday.` : undefined}>
    {#if usage}
      <div class="space-y-4">
        <UsageMeter label="Stacks credits" used={usage.tokens.spent} budget={usage.tokens.budget} format={tokens} />
        <UsageMeter label="Reading files" used={usage.ingestion_tokens.spent} budget={usage.ingestion_tokens.budget} format={tokens} />
        <UsageMeter label="Cloud storage" used={usage.storage_bytes.used} budget={usage.storage_bytes.budget} format={formatBytes} />
        <p class="text-xs text-subtle">Calls with your own key are never counted.</p>
      </div>
    {/if}
  </Card>

  <Card title="Your own keys" description="Use your provider account instead of Stacks credits. Keys are encrypted and never shown again." class="lg:col-span-2">
    {#if providers.length === 0}
      <p class="text-sm text-muted">Your plan has no provider that takes an own key.</p>
    {:else}
      <ul class="space-y-4">
        {#each providers as provider (provider.preset)}
          {@const saved = keyFor(provider.preset)}
          <li>
            <div class="flex items-center justify-between gap-3">
              <p class="text-sm font-medium text-fg">{provider.label}</p>
              {#if saved}
                <span class="text-xs text-muted">ends in {saved.last4} · saved {timeAgo(saved.updated_at)}</span>
              {/if}
            </div>
            <form
              class="mt-2 flex items-end gap-2"
              onsubmit={(event) => {
                event.preventDefault();
                void saveKey(provider.preset);
              }}
            >
              <div class="flex-1">
                <TextInput
                  type="password"
                  autocomplete="off"
                  aria-label={`${provider.label} key`}
                  placeholder={saved ? 'Replace the key' : 'Paste a key'}
                  bind:value={drafts[provider.preset]}
                />
              </div>
              <Button type="submit" size="sm" loading={savingKey === provider.preset} disabled={!(drafts[provider.preset] ?? '').trim()}>Save</Button>
              {#if saved}
                <Button type="button" size="sm" variant="ghost" onclick={() => removeKey(provider.preset)}>Remove</Button>
              {/if}
            </form>
          </li>
        {/each}
      </ul>
    {/if}
  </Card>

  <Card title="Change password" description="Every device is signed out afterwards.">
    <form class="space-y-3" onsubmit={changePassword}>
      <TextInput label="Current password" type="password" autocomplete="current-password" required bind:value={current} />
      <TextInput label="New password" type="password" autocomplete="new-password" hint="At least 12 characters." required bind:value={next} />
      {#if passwordError}<p role="alert" class="text-sm text-danger-text">{passwordError}</p>{/if}
      <Button type="submit" variant="secondary" loading={changing}>Change password</Button>
    </form>
  </Card>
</div>

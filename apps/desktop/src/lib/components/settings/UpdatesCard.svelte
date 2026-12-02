<script lang="ts">
  import Button from '@stacks/ui/Button.svelte';
  import Card from '@stacks/ui/Card.svelte';
  import Icon from '@stacks/ui/Icon.svelte';
  import { updates } from '$lib/stores/updates.svelte';
  import { percent } from '$lib/utils/updates';

  let { version = null }: { version?: string | null } = $props();
  let progress = $derived(percent(updates.downloaded, updates.total));
</script>

{#if updates.supported}
  <Card
    title="Updates"
    description="New versions are signed, and Stacks checks the signature before installing. Updating doesn't touch your library."
  >
    <div class="flex flex-col gap-4">
      <div class="flex flex-wrap items-center gap-3">
        <p class="min-w-0 flex-1 text-sm text-fg">
          {#if updates.phase === 'checking'}
            Checking for updates…
          {:else if updates.phase === 'available' && updates.info}
            Stacks {updates.info.version} is available. You have {updates.info.current_version}.
          {:else if updates.phase === 'downloading'}
            Downloading{progress === null ? '…' : ` · ${progress}%`}
          {:else if updates.phase === 'installing'}
            Installing. Stacks restarts in a moment.
          {:else if updates.phase === 'current'}
            <Icon name="check" class="mr-1 inline h-4 w-4 text-success-text" />
            Stacks{version ? ` ${version}` : ''} is up to date.
          {:else}
            You have Stacks{version ? ` ${version}` : ''}.
          {/if}
        </p>
        {#if updates.phase === 'available'}
          <Button size="sm" onclick={() => updates.install()}>
            <Icon name="download" class="h-4 w-4" /> Restart to update
          </Button>
        {:else}
          <Button
            variant="secondary"
            size="sm"
            loading={updates.phase === 'checking'}
            disabled={updates.busy}
            onclick={() => updates.check()}
          >
            <Icon name="refresh" class="h-4 w-4" /> Check for updates
          </Button>
        {/if}
      </div>
      {#if updates.phase === 'error' && updates.error}
        <p class="text-sm text-danger-text">{updates.error}</p>
      {/if}
      <label class="flex items-start gap-2 text-sm text-fg">
        <input
          type="checkbox"
          class="mt-0.5"
          checked={updates.auto}
          onchange={(event) => updates.setAuto(event.currentTarget.checked)}
        />
        <span>
          Check for updates automatically
          <span class="block text-xs text-subtle">
            When Stacks opens, a few times a day at most. This asks github.com for the newest
            release; nothing about your library is sent.
          </span>
        </span>
      </label>
    </div>
  </Card>
{/if}

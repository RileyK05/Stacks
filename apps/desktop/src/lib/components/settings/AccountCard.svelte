<script lang="ts">
  import { isTauri } from '@tauri-apps/api/core';
  import { openUrl } from '@tauri-apps/plugin-opener';
  import { onDestroy, onMount } from 'svelte';
  import { api } from '$lib/api/client';
  import type { components } from '$lib/api/schema';
  import Badge from '@stacks/ui/Badge.svelte';
  import Button from '@stacks/ui/Button.svelte';
  import Card from '@stacks/ui/Card.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import { timeAgo } from '@stacks/ui/format';
  import { toast } from '$lib/stores/toast.svelte';

  // The optional Stacks account (phase 7). Signing in happens in the
  // browser (PKCE through this app's loopback address); afterwards the user
  // picks which courses to keep in the cloud. Every course starts local
  // (DE-04), and switching one off never deletes anything.

  type Status = components['schemas']['AccountStatus'];

  let status = $state<Status | null>(null);
  let error = $state<unknown>(null);
  let busy = $state(false);
  let waiting = $state(false);
  let poll: ReturnType<typeof setInterval> | undefined;

  onMount(() => {
    void load();
  });
  onDestroy(() => clearInterval(poll));

  async function load() {
    try {
      const { data } = await api.GET('/account');
      status = data ?? null;
      error = null;
      if (status?.signed_in && waiting) {
        waiting = false;
        clearInterval(poll);
        toast(`Signed in as ${status.email}.`);
      }
    } catch (caught) {
      error = caught;
    }
  }

  async function signIn() {
    if (busy) return;
    busy = true;
    try {
      const { data } = await api.POST('/account/sign-in');
      const url = data!.url;
      if (isTauri()) await openUrl(url);
      else window.open(url, '_blank', 'noopener');
      waiting = true;
      clearInterval(poll);
      let tries = 0;
      poll = setInterval(() => {
        tries += 1;
        if (tries > 150) {
          clearInterval(poll);
          waiting = false;
        }
        void load();
      }, 2000);
    } catch (caught) {
      error = caught;
    } finally {
      busy = false;
    }
  }

  async function signOut() {
    if (busy) return;
    busy = true;
    try {
      await api.POST('/account/sign-out');
      toast('Signed out. Your courses stay on this computer.');
      await load();
    } catch (caught) {
      error = caught;
    } finally {
      busy = false;
    }
  }

  async function setCloud(courseId: string, cloud: boolean) {
    try {
      await api.PUT('/account/courses/{course_id}', { params: { path: { course_id: courseId } }, body: { cloud } });
      await load();
      if (cloud) void syncNow(true);
    } catch (caught) {
      error = caught;
    }
  }

  async function syncNow(quiet = false) {
    if (busy) return;
    busy = true;
    try {
      const { data } = await api.POST('/account/sync');
      if (!quiet) toast(`Synced: ${data!.pushed} sent, ${data!.pulled} received.`);
      await load();
    } catch (caught) {
      error = caught;
      await load();
    } finally {
      busy = false;
    }
  }

  async function doneOffering() {
    await api.POST('/account/offered');
    await load();
  }
</script>

<Card
  title="Stacks account"
  description="Optional. Keep chosen courses in sync with the web app and your other computers, and use your plan’s credits."
>
  {#if error}<div class="mb-3"><ErrorBanner {error} /></div>{/if}
  {#if !status}
    <p class="text-sm text-muted">Loading…</p>
  {:else if !status.signed_in}
    <p class="text-sm text-muted">
      Stacks works fully without an account. Signing in opens {status.server} in your browser.
    </p>
    <div class="mt-3 flex items-center gap-3">
      <Button onclick={signIn} loading={busy}>Sign in</Button>
      {#if waiting}<span class="text-sm text-muted">Waiting for the browser…</span>{/if}
    </div>
  {:else}
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="text-sm">
        <p class="font-medium text-fg">{status.email}</p>
        <p class="text-xs text-muted">
          {status.last_sync_at ? `Last synced ${timeAgo(new Date(status.last_sync_at * 1000).toISOString())}` : 'Not synced yet'}
        </p>
      </div>
      <div class="flex gap-2">
        <Button size="sm" variant="secondary" onclick={() => syncNow()} loading={busy}>Sync now</Button>
        <Button size="sm" variant="ghost" onclick={signOut}>Sign out</Button>
      </div>
    </div>
    {#if status.last_sync_error}
      <p class="mt-2 text-xs text-danger-text">Last sync failed: {status.last_sync_error}</p>
    {/if}

    {#if !status.offered}
      <div class="mt-4 rounded-xl border border-accent/40 bg-accent-soft px-4 py-3 text-sm text-fg">
        Choose which courses to keep in the cloud. Every course stays on this computer only until you switch it on.
        <button class="ml-1 font-medium text-accent-text underline" onclick={doneOffering}>Done</button>
      </div>
    {/if}

    {#if status.courses.length === 0}
      <p class="mt-4 text-sm text-muted">No courses yet.</p>
    {:else}
      <ul class="mt-4 divide-y divide-line rounded-xl border border-line">
        {#each status.courses as course (course.course_id)}
          <li class="flex items-center gap-3 px-3 py-2.5">
            <div class="min-w-0 flex-1">
              <p class="truncate text-sm text-fg">{course.name}</p>
              {#if course.local_only_reason}
                <p class="text-xs text-warning-text">Kept on this computer: {course.local_only_reason}</p>
              {/if}
            </div>
            {#if course.cloud}<Badge tone="success" dot>In the cloud</Badge>{/if}
            <label class="flex items-center gap-2 text-xs text-muted">
              <input
                type="checkbox"
                checked={course.cloud}
                onchange={(event) => setCloud(course.course_id, event.currentTarget.checked)}
              />
              Sync
            </label>
          </li>
        {/each}
      </ul>
    {/if}
    <p class="mt-3 text-xs text-subtle">
      Synced courses send their files and chats to {status.server}. Switching a course off stops sending it; nothing is deleted.
    </p>
  {/if}
</Card>

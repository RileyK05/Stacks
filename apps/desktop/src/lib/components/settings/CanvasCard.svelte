<script lang="ts">
  import { goto } from '$app/navigation';
  import { invoke, isTauri } from '@tauri-apps/api/core';
  import { onMount } from 'svelte';
  import { api } from '$lib/api/client';
  import { ApiError } from '$lib/api/errors';
  import type { components } from '$lib/api/schema';
  import Button from '$lib/components/Button.svelte';
  import Card from '$lib/components/Card.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import TextInput from '$lib/components/TextInput.svelte';
  import { confirmDialog } from '$lib/stores/confirm.svelte';
  import { toast } from '$lib/stores/toast.svelte';
  import { canvasOrigin } from '$lib/utils/canvas';

  type Connection = components['schemas']['CanvasConnection'];
  type CanvasCourse = components['schemas']['CanvasCourseView'];

  let connection = $state<Connection | null>(null);
  let courses = $state<CanvasCourse[] | null>(null);
  let host = $state('');
  let token = $state('');
  let busy = $state(false);
  let linking = $state<number | null>(null);
  let error = $state<unknown>(null);
  // The sign-in window is open and waiting for the student.
  let signingIn = $state(false);
  let signInNote = $state('');
  // Signing in through a Canvas window needs the desktop shell.
  const desktop = isTauri();

  function origin(): string | null {
    const found = canvasOrigin(host);
    if (!found) error = new Error("Enter your school's Canvas address, like canvas.yourschool.edu.");
    return found;
  }

  async function openSignIn() {
    const site = origin();
    if (!site || busy) return;
    busy = true;
    try {
      await invoke('canvas_sign_in', { host: site });
      signingIn = true;
      signInNote = '';
      error = null;
    } catch (caught) {
      error = new Error(String(caught));
    } finally {
      busy = false;
    }
  }

  async function finishSignIn() {
    const site = origin();
    if (!site || busy) return;
    busy = true;
    signInNote = '';
    try {
      const cookie = await invoke<string>('canvas_session', { host: site });
      let data: Connection | undefined;
      try {
        ({ data } = await api.PUT('/canvas/session', { body: { host: site, cookie } }));
      } catch (caught) {
        // Canvas does not know the window's session yet: still signing in.
        if (caught instanceof ApiError && caught.status === 401) {
          signInNote = 'Canvas has not signed you in yet. Finish signing in in the Canvas window, then click Done again.';
          return;
        }
        throw caught;
      }
      if (!data) throw new Error('Could not connect to Canvas.');
      connection = data;
      signingIn = false;
      error = null;
      await invoke('close_canvas_sign_in');
      toast(`Signed in to Canvas${data.user_name ? ` as ${data.user_name}` : ''}.`);
      await loadCourses();
    } catch (caught) {
      error = caught instanceof Error ? caught : new Error(String(caught));
    } finally {
      busy = false;
    }
  }

  onMount(() => {
    void load();
  });

  async function load() {
    try {
      const { data, error: err } = await api.GET('/canvas/connection');
      if (err || !data) throw err ?? new Error('Could not read the Canvas connection.');
      connection = data;
      error = null;
      if (data.connected) await loadCourses();
    } catch (caught) {
      error = caught;
    }
  }

  async function loadCourses() {
    const { data, error: err } = await api.GET('/canvas/courses');
    if (err || !data) throw err ?? new Error('Could not list your Canvas courses.');
    courses = data;
  }

  async function connect() {
    if (busy) return;
    busy = true;
    try {
      const { data, error: err } = await api.PUT('/canvas/connection', { body: { host, token } });
      if (err || !data) throw err ?? new Error('Could not connect to Canvas.');
      connection = data;
      token = '';
      error = null;
      toast(`Connected to Canvas${data.user_name ? ` as ${data.user_name}` : ''}.`);
      await loadCourses();
    } catch (caught) {
      error = caught;
    } finally {
      busy = false;
    }
  }

  async function disconnect() {
    const ok = await confirmDialog({
      title: 'Disconnect Canvas?',
      message: `Stacks forgets the ${connection?.method === 'session' ? 'Canvas sign-in' : 'access token'}. Linked courses keep everything already synced, and sync again once you reconnect.`,
      confirmLabel: 'Disconnect'
    });
    if (!ok) return;
    busy = true;
    try {
      const { error: err } = await api.DELETE('/canvas/connection');
      if (err) throw err;
      connection = { connected: false };
      courses = null;
    } catch (caught) {
      error = caught;
    } finally {
      busy = false;
    }
  }

  async function link(course: CanvasCourse) {
    if (linking !== null) return;
    linking = course.canvas_course_id;
    try {
      const { data, error: err } = await api.POST('/canvas/courses/{canvas_course_id}/link', {
        params: { path: { canvas_course_id: course.canvas_course_id } },
        body: {}
      });
      if (err || !data) throw err ?? new Error('Could not import this course.');
      await loadCourses();
      const linked = courses?.find((item) => item.canvas_course_id === course.canvas_course_id);
      toast(`Importing ${course.name}. Its files are downloading.`);
      if (linked?.course_id) await goto(`/courses/${linked.course_id}`);
    } catch (caught) {
      error = caught;
    } finally {
      linking = null;
    }
  }

  async function syncAll() {
    busy = true;
    try {
      const { data, error: err } = await api.POST('/canvas/sync');
      if (err || !data) throw err ?? new Error('Could not start the sync.');
      toast(data.length ? `Syncing ${data.length} course${data.length === 1 ? '' : 's'} with Canvas.` : 'No course is linked to Canvas yet.');
    } catch (caught) {
      error = caught;
    } finally {
      busy = false;
    }
  }

  let linkedCount = $derived(courses?.filter((course) => course.course_id).length ?? 0);
</script>

<Card
  title="Canvas"
  description="Import your Canvas courses, and keep their files, pages, module weeks and assignments in step. Stacks only reads from Canvas: it never submits, posts or changes anything there."
>
  {#if error}<ErrorBanner {error} />{/if}
  {#if connection && !connection.connected}
    <div class="flex flex-col gap-4">
      <TextInput
        label="Canvas address"
        placeholder="canvas.yourschool.edu"
        bind:value={host}
        required
        disabled={busy || signingIn}
        autocomplete="url"
        hint="The start of the address when you open Canvas, before /courses."
      />
      {#if desktop}
        {#if signingIn}
          <div class="flex flex-col gap-3 rounded-xl border border-line bg-surface-2 p-4 text-sm text-muted">
            <p>
              Sign in in the Canvas window the way you always do. When you see your Canvas dashboard, come back and click
              Done.
            </p>
            {#if signInNote}<p class="text-warning-text">{signInNote}</p>{/if}
            <div class="flex flex-wrap gap-2">
              <Button onclick={finishSignIn} loading={busy}><Icon name="check" class="h-4 w-4" /> Done</Button>
              <Button variant="secondary" onclick={openSignIn} disabled={busy}>Show the window</Button>
              <Button variant="ghost" onclick={() => { signingIn = false; void invoke('close_canvas_sign_in'); }} disabled={busy}>
                Cancel
              </Button>
            </div>
          </div>
        {:else}
          <div><Button onclick={openSignIn} loading={busy} disabled={!host.trim()}><Icon name="globe" class="h-4 w-4" /> Sign in to Canvas</Button></div>
        {/if}
        <p class="text-xs leading-relaxed text-subtle">
          Opens your school's Canvas in a Stacks window. Your password goes only to your school; Stacks keeps the
          signed-in session in your system's credential store and reads your courses with it. When the session ends,
          sign in again here.
        </p>
      {/if}
      <details class="text-sm" open={!desktop}>
        <summary class="cursor-pointer text-muted hover:text-fg">{desktop ? 'Use an access token instead' : 'Connect with an access token'}</summary>
        <form
          class="mt-3 flex flex-col gap-3"
          onsubmit={(event) => {
            event.preventDefault();
            void connect();
          }}
        >
          <TextInput
            label="Access token"
            type="password"
            bind:value={token}
            required
            disabled={busy}
            autocomplete="off"
            hint="Kept in your system's credential store, not in Stacks' files."
          />
          <p class="text-xs leading-relaxed text-subtle">
            Where your school allows them: in Canvas, Account → Settings → New access token. You can delete it in Canvas at
            any time.
          </p>
          <div><Button type="submit" variant="secondary" loading={busy}><Icon name="key" class="h-4 w-4" /> Connect with token</Button></div>
        </form>
      </details>
    </div>
  {:else if connection?.connected}
    <div class="flex flex-col gap-4">
      <div class="flex flex-wrap items-center gap-2 text-sm text-muted">
        <Icon name="check" class="h-4 w-4 text-success-text" />
        <span class="min-w-0 flex-1">
          Connected to <span class="font-medium text-fg">{connection.host?.replace(/^https?:\/\//, '')}</span>{#if connection.user_name}
            as <span class="font-medium text-fg">{connection.user_name}</span>{/if}
        </span>
        <Button variant="secondary" size="sm" onclick={syncAll} disabled={busy || linkedCount === 0}>
          <Icon name="refresh" class="h-4 w-4" /> Sync linked courses
        </Button>
        <Button variant="ghost" size="sm" onclick={disconnect} disabled={busy}>Disconnect</Button>
      </div>
      {#if courses === null}
        <p class="text-sm text-subtle">Reading your courses…</p>
      {:else if courses.length === 0}
        <p class="text-sm text-subtle">Canvas lists no current courses for this account.</p>
      {:else}
        <ul class="divide-y divide-line rounded-xl border border-line">
          {#each courses as course (course.canvas_course_id)}
            <li class="flex flex-wrap items-center gap-3 px-4 py-3">
              <div class="min-w-0 flex-1">
                <p class="truncate text-sm font-medium text-fg">{course.name}</p>
                <p class="text-xs text-subtle">{[course.course_code, course.term].filter(Boolean).join(' · ')}</p>
              </div>
              {#if course.course_id}
                <Button variant="ghost" size="sm" onclick={() => goto(`/courses/${course.course_id}`)}>
                  Open <Icon name="arrow-right" class="h-4 w-4" />
                </Button>
              {:else}
                <Button variant="secondary" size="sm" loading={linking === course.canvas_course_id} disabled={linking !== null} onclick={() => link(course)}>
                  <Icon name="download" class="h-4 w-4" /> Import
                </Button>
              {/if}
            </li>
          {/each}
        </ul>
      {/if}
    </div>
  {/if}
</Card>

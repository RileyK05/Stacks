<script lang="ts">
  import { untrack } from 'svelte';
  import { api } from '$lib/api/client';
  import type { components } from '$lib/api/schema';
  import { APP_TOKEN_HEADER, apiBase, appToken, backendConnected } from '$lib/api/backend';
  import Button from '$lib/components/Button.svelte';
  import EmptyState from '$lib/components/EmptyState.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { confirmDialog } from '$lib/stores/confirm.svelte';
  import {
    KIND_LABELS,
    formatDue,
    formatPercent,
    localToday,
    parsePercent,
    relativeDue,
    standingText,
    type AssessmentKind
  } from '$lib/utils/assessments';

  type Assessment = components['schemas']['Assessment'];
  type Standing = components['schemas']['Standing'];
  type Update = components['schemas']['AssessmentUpdate'];

  let {
    courseId,
    sources = []
  }: { courseId: string; sources?: { source_id: string; filename: string }[] } = $props();

  let rows = $state<Assessment[]>([]);
  let standing = $state<Standing | null>(null);
  let loading = $state(true);
  let error = $state<unknown>(null);
  let busyId = $state<string | null>(null);
  let exporting = $state(false);
  let today = $state(localToday());
  let draft = $state({ title: '', kind: 'other' as AssessmentKind, due_date: '', weight: '' });

  const kinds = Object.entries(KIND_LABELS) as [AssessmentKind, string][];
  let live = $derived(rows.filter((row) => row.status !== 'dismissed'));
  let dismissed = $derived(rows.filter((row) => row.status === 'dismissed'));
  let filenames = $derived(new Map(sources.map((source) => [source.source_id, source.filename])));
  let filter = $state('');
  let statusFilter = $state<'all' | 'open' | 'done'>('all');

  async function exportCalendar() {
    if (exporting || !backendConnected()) return;
    exporting = true;
    try {
      const token = appToken();
      const response = await fetch(`${apiBase()}/courses/${courseId}/calendar.ics`, {
        headers: token ? { [APP_TOKEN_HEADER]: token } : undefined
      });
      if (!response.ok) throw new Error(`Could not export the calendar (${response.status}).`);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'course-calendar.ics';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (caught) {
      error = caught;
    } finally {
      exporting = false;
    }
  }

  const filteredLive = $derived.by(() => {
    const term = filter.trim().toLowerCase();
    return live.filter((row) => {
      if (statusFilter === 'open' && row.status !== 'open') return false;
      if (statusFilter === 'done' && row.status !== 'done') return false;
      return !term || row.title.toLowerCase().includes(term);
    });
  });

  $effect(() => {
    const current = courseId;
    untrack(() => {
      rows = [];
      standing = null;
      loading = true;
      void load(current);
    });
  });

  async function load(current = courseId) {
    try {
      const { data, error: err } = await api.GET('/courses/{course_id}/assessments', {
        params: { path: { course_id: current } }
      });
      if (err || !data) throw err ?? new Error('Could not load assessments.');
      if (current !== courseId) return;
      rows = data.assessments;
      standing = data.standing;
      today = localToday();
      error = null;
    } catch (caught) {
      if (current === courseId) error = caught;
    } finally {
      if (current === courseId) loading = false;
    }
  }

  async function act(id: string, action: () => Promise<{ error?: unknown }>) {
    if (busyId) return;
    busyId = id;
    error = null;
    try {
      const { error: err } = await action();
      if (err) throw err;
      await load();
    } catch (caught) {
      error = caught;
    } finally {
      busyId = null;
    }
  }

  function update(row: Assessment, body: Update) {
    return act(row.assessment_id, () =>
      api.PATCH('/courses/{course_id}/assessments/{assessment_id}', {
        params: { path: { course_id: courseId, assessment_id: row.assessment_id } },
        body
      })
    );
  }

  function updatePercent(row: Assessment, field: 'weight' | 'grade', text: string) {
    const value = parsePercent(text, field === 'grade' ? 200 : 100);
    if (value === undefined) {
      error = new Error(
        field === 'grade' ? 'A grade is a percent from 0 to 200, like 92.' : 'A weight is a percent from 0 to 100, like 20.'
      );
      return;
    }
    if (value === (row[field] ?? null)) return;
    void update(row, { [field]: value });
  }

  function updateTitle(row: Assessment, text: string) {
    const title = text.trim();
    if (!title || title === row.title) return;
    void update(row, { title });
  }

  async function remove(row: Assessment) {
    const derived = row.from_syllabus || row.from_canvas;
    const ok = await confirmDialog({
      title: derived ? 'Hide this assessment?' : 'Delete this assessment?',
      message: derived
        ? `It stays hidden even when ${row.from_canvas ? 'Canvas syncs' : 'the syllabus is read'} again. You can restore it below.`
        : 'It was added by hand, so it is deleted for good.',
      confirmLabel: derived ? 'Hide' : 'Delete'
    });
    if (!ok) return;
    await act(row.assessment_id, () =>
      api.DELETE('/courses/{course_id}/assessments/{assessment_id}', {
        params: { path: { course_id: courseId, assessment_id: row.assessment_id } }
      })
    );
  }

  /** Back to what the row's source says: Canvas when Canvas backs it. */
  function useSource(row: Assessment) {
    const path = { course_id: courseId, assessment_id: row.assessment_id };
    return act(row.assessment_id, () =>
      row.from_canvas
        ? api.POST('/courses/{course_id}/assessments/{assessment_id}/use-canvas', { params: { path } })
        : api.POST('/courses/{course_id}/assessments/{assessment_id}/use-syllabus', { params: { path } })
    );
  }

  async function add(event: SubmitEvent) {
    event.preventDefault();
    const title = draft.title.trim();
    if (!title) return;
    const weight = parsePercent(draft.weight);
    if (weight === undefined) {
      error = new Error('A weight is a percent from 0 to 100, like 20.');
      return;
    }
    await act('new', () =>
      api.POST('/courses/{course_id}/assessments', {
        params: { path: { course_id: courseId } },
        body: { title, kind: draft.kind, due_date: draft.due_date || null, weight, status: 'open' }
      })
    );
    if (!error) draft = { title: '', kind: draft.kind, due_date: '', weight: '' };
  }

  function originLabel(row: Assessment): string {
    if (row.origin === 'canvas') return row.canvas_group ? `from Canvas · ${row.canvas_group}` : 'from Canvas';
    if (row.origin === 'syllabus') return 'from the syllabus';
    return row.from_syllabus || row.from_canvas ? 'edited by you' : 'added by you';
  }

  function where(evidence: Assessment['evidence'][number]): string {
    const name = filenames.get(evidence.source_id) ?? 'Removed source';
    return evidence.label ? `${name} · ${evidence.label}` : name;
  }

  const field = 'h-7 rounded-md border border-line bg-surface px-2 text-xs text-fg placeholder:text-subtle disabled:opacity-50';
</script>

<div class="flex flex-col gap-5 pb-8">
  <div class="flex items-start justify-between gap-3">
    <div>
      <h2 class="font-display text-xl text-fg">Assessments</h2>
      <p class="mt-1 text-sm text-muted">
        What this course is graded on, read from the syllabus and, for a linked course, from Canvas. Your edits, grades and
        hidden items are kept when either is read again.
      </p>
    </div>
    <div class="flex flex-wrap items-center gap-2">
      <Button variant="secondary" size="sm" loading={exporting} onclick={exportCalendar}>
        <Icon name="calendar" class="h-3.5 w-3.5" /> Export .ics
      </Button>
      <Button variant="secondary" size="sm" onclick={() => load()}>Refresh</Button>
    </div>
  </div>

  {#if error}<ErrorBanner {error} />{/if}

  {#if standing && standingText(standing)}
    <p class="rounded-lg bg-surface-2 px-3 py-2 text-sm text-fg">{standingText(standing)}</p>
  {/if}

  {#if loading}
    <p class="text-sm text-muted">Loading assessments…</p>
  {:else if live.length === 0}
    <EmptyState
      icon="clock"
      title="No assessments yet"
      message="Set a source's type to Syllabus and its grade breakdown and exam dates appear here. You can also add them by hand."
    />
  {:else}
    <div class="flex flex-wrap items-center gap-2 rounded-xl border border-line bg-surface px-3 py-2 shadow-card">
      <div class="relative">
        <Icon name="search" class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-subtle" />
        <label for="assessment-filter" class="sr-only">Find an assessment</label>
        <input
          id="assessment-filter"
          bind:value={filter}
          type="text"
          aria-label="Find an assessment"
          placeholder="Find an assessment…"
          class="h-8 w-44 rounded-lg border border-line bg-surface pl-8 pr-2.5 text-[12px] text-fg placeholder:text-subtle focus:border-accent focus:outline-none"
        />
      </div>
      <label for="assessment-status" class="sr-only">Filter by state</label>
      <select
        id="assessment-status"
        bind:value={statusFilter}
        class="h-8 rounded-lg border border-line bg-surface px-2 text-[12px] text-fg focus:border-accent focus:outline-none"
      >
        <option value="all">All</option>
        <option value="open">Open</option>
        <option value="done">Done</option>
      </select>
      <span class="ml-auto text-[11px] text-subtle">{filteredLive.length} of {live.length}</span>
      {#if filter || statusFilter !== 'all'}
        <button
          type="button"
          onclick={() => {
            filter = '';
            statusFilter = 'all';
          }}
          class="text-[11px] font-medium text-accent-text hover:underline"
        >
          Clear
        </button>
      {/if}
    </div>

    {#if filteredLive.length === 0}
      <p class="rounded-xl border border-dashed border-line-strong px-4 py-6 text-center text-sm text-muted">
        No assessments match that filter.{' '}
        <button
          type="button"
          onclick={() => {
            filter = '';
            statusFilter = 'all';
          }}
          class="font-medium text-accent-text hover:underline"
        >
          Show all
        </button>
      </p>
    {:else}
      <ul class="flex flex-col gap-2" aria-label="Assessments">
        {#each filteredLive as row (row.assessment_id)}
        {@const busy = busyId === row.assessment_id}
        {@const past = row.due_date !== null && row.due_date !== undefined && row.due_date < today}
        <li class={`rounded-xl border border-line p-3 ${row.status === 'done' ? 'opacity-70' : ''}`}>
          <div class="flex flex-wrap items-center gap-2">
            <input
              type="checkbox"
              aria-label={`Done: ${row.title}`}
              checked={row.status === 'done'}
              disabled={busy}
              onchange={(event) => update(row, { status: event.currentTarget.checked ? 'done' : 'open' })}
            />
            <input
              aria-label="Title"
              class={`${field} min-w-0 flex-1 text-sm font-medium`}
              value={row.title}
              disabled={busy}
              onchange={(event) => updateTitle(row, event.currentTarget.value)}
              onkeydown={(event) => { if (event.key === 'Enter') event.currentTarget.blur(); }}
            />
            <button
              type="button"
              class="rounded-md p-1 text-subtle hover:bg-surface-2 hover:text-fg disabled:opacity-50"
              aria-label={`Remove ${row.title}`}
              disabled={busy}
              onclick={() => remove(row)}
            >
              <Icon name="trash" class="h-3.5 w-3.5" />
            </button>
          </div>
          <div class="mt-2 flex flex-wrap items-center gap-2 text-xs text-subtle">
            <select
              aria-label={`Kind of ${row.title}`}
              class={field}
              value={row.kind}
              disabled={busy}
              onchange={(event) => update(row, { kind: event.currentTarget.value as AssessmentKind })}
            >
              {#each kinds as [value, label] (value)}<option {value}>{label}</option>{/each}
            </select>
            <input
              type="date"
              aria-label={`Due date of ${row.title}`}
              class={field}
              value={row.due_date ?? ''}
              disabled={busy}
              onchange={(event) => update(row, { due_date: event.currentTarget.value || null })}
            />
            <input
              type="time"
              aria-label={`Due time of ${row.title}`}
              class={field}
              value={row.due_time ?? ''}
              disabled={busy || !row.due_date}
              onchange={(event) => update(row, { due_time: event.currentTarget.value || null })}
            />
            <span class={past && row.status === 'open' ? 'text-warning-text' : ''}>
              {formatDue(row.due_date, row.due_time)}{row.due_date ? ` (${relativeDue(row.due_date, today)})` : ''}
            </span>
          </div>
          <div class="mt-2 flex flex-wrap items-center gap-2 text-xs text-subtle">
            <span>Weight</span>
            <input
              aria-label={`Weight of ${row.title}`}
              class={`${field} w-16`}
              placeholder="none"
              inputmode="decimal"
              value={formatPercent(row.weight)}
              disabled={busy}
              onchange={(event) => updatePercent(row, 'weight', event.currentTarget.value)}
              onkeydown={(event) => { if (event.key === 'Enter') event.currentTarget.blur(); }}
            />%
            <span class="ml-2">Grade</span>
            <input
              aria-label={`Grade for ${row.title}`}
              class={`${field} w-16`}
              placeholder="—"
              inputmode="decimal"
              value={formatPercent(row.grade)}
              disabled={busy}
              onchange={(event) => updatePercent(row, 'grade', event.currentTarget.value)}
              onkeydown={(event) => { if (event.key === 'Enter') event.currentTarget.blur(); }}
            />%
            {#if row.grade_from_canvas && row.grade !== null}<span title="Updated from the Canvas gradebook on each sync">(Canvas)</span>{/if}
            <span class="ml-2">{originLabel(row)}</span>
            {#if (row.from_syllabus || row.from_canvas) && row.origin === 'user'}
              <button
                type="button"
                class="text-accent-text underline-offset-2 hover:underline disabled:opacity-50"
                disabled={busy}
                onclick={() => useSource(row)}
              >
                {row.from_canvas ? 'Use Canvas' : 'Use the syllabus'}
              </button>
            {/if}
          </div>
          {#if row.evidence.length > 0}
            <details class="mt-2 text-xs">
              <summary class="cursor-pointer text-subtle hover:text-fg">Where this came from</summary>
              <ul class="mt-1 flex flex-col gap-1">
                {#each row.evidence as evidence, index (index)}
                  <li class="rounded-md bg-surface-2 px-2 py-1">
                    <span class="text-muted">{where(evidence)}:</span>
                    <span class="text-fg">{evidence.text}</span>
                  </li>
                {/each}
              </ul>
            </details>
          {/if}
        </li>
      {/each}
      </ul>
    {/if}
  {/if}

  <form class="flex flex-wrap items-end gap-2 rounded-xl border border-dashed border-line p-3" onsubmit={add}>
    <input aria-label="New assessment title" class={`${field} min-w-40 flex-1`} placeholder="Add an assessment, like Lab report 3" bind:value={draft.title} />
    <select aria-label="New assessment kind" class={field} bind:value={draft.kind}>
      {#each kinds as [value, label] (value)}<option {value}>{label}</option>{/each}
    </select>
    <input type="date" aria-label="New assessment due date" class={field} bind:value={draft.due_date} />
    <input aria-label="New assessment weight" class={`${field} w-20`} placeholder="weight %" inputmode="decimal" bind:value={draft.weight} />
    <Button size="sm" type="submit" loading={busyId === 'new'} disabled={!draft.title.trim()}>
      <Icon name="plus" class="h-3.5 w-3.5" /> Add
    </Button>
  </form>

  {#if dismissed.length > 0}
    <details class="text-sm">
      <summary class="cursor-pointer text-muted hover:text-fg">Hidden ({dismissed.length})</summary>
      <ul class="mt-2 flex flex-col gap-1">
        {#each dismissed as row (row.assessment_id)}
          <li class="flex items-center justify-between gap-2 rounded-md bg-surface-2 px-3 py-1.5">
            <span class="text-fg">{row.title}</span>
            <button
              type="button"
              class="text-xs text-accent-text underline-offset-2 hover:underline disabled:opacity-50"
              disabled={busyId === row.assessment_id}
              onclick={() => useSource(row)}
            >
              Restore
            </button>
          </li>
        {/each}
      </ul>
    </details>
  {/if}
</div>

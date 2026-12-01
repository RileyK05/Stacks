<script lang="ts">
  import { api } from '$lib/api/client';
  import type { paths } from '$lib/api/schema';
  import Badge from '@stacks/ui/Badge.svelte';
  import Button from '@stacks/ui/Button.svelte';
  import Card from '@stacks/ui/Card.svelte';
  import EmptyState from '@stacks/ui/EmptyState.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '@stacks/ui/Icon.svelte';
  import Select from '@stacks/ui/Select.svelte';
  import Spinner from '@stacks/ui/Spinner.svelte';
  import { confirmDialog } from '$lib/stores/confirm.svelte';
  import { toast } from '$lib/stores/toast.svelte';
  import { formatBytes } from '@stacks/ui/format';
  import { humanize, plural } from '@stacks/ui/labels';
  import { NOTE_MAX_CHARS, noteFile, noteProblem } from '$lib/utils/noteFile';
  import { formatWeeks, parseWeeks, sameWeeks, weekOriginLabel } from '$lib/utils/weeks';

  type SourceView =
    paths['/courses/{course_id}/sources']['get']['responses'][200]['content']['application/json'][number];
  type UploadBody = NonNullable<
    paths['/courses/{course_id}/sources']['post']['requestBody']
  >['content']['multipart/form-data'];
  type SourceType = NonNullable<UploadBody['source_type']>;
  type SourceChoice = SourceType | 'auto';

  interface Props {
    courseId: string;
    sources: SourceView[];
    onchanged: () => Promise<void>;
    statusNotice?: string;
  }

  interface PendingFile {
    key: string;
    filename: string;
    position: number;
    total: number;
    state: 'waiting' | 'uploading';
  }

  let { courseId, sources, onchanged, statusNotice = '' }: Props = $props();

  let sourceType = $state<SourceChoice>('auto');
  let uploading = $state(false);
  let pendingFiles = $state<PendingFile[]>([]);
  let uploadError = $state<unknown>(null);
  let actionError = $state<unknown>(null);
  let dragOver = $state(false);
  /** The source with a retry / reindex / remove / type change in flight. */
  let busyId = $state<string | null>(null);
  let menuFor = $state<string | null>(null);
  let fileInput = $state<HTMLInputElement | null>(null);
  let filter = $state('');
  let statusFilter = $state<'all' | 'indexed' | 'pending' | 'failed'>('all');

  function statusOf(source: SourceView): 'indexed' | 'pending' | 'failed' {
    if (source.status === 'indexed') return 'indexed';
    if (source.status === 'failed') return 'failed';
    return 'pending';
  }

  const filteredSources = $derived.by(() => {
    const term = filter.trim().toLowerCase();
    return sources.filter((source) => {
      if (statusFilter !== 'all' && statusOf(source) !== statusFilter) return false;
      if (!term) return true;
      return (
        source.filename.toLowerCase().includes(term) ||
        source.source_type.replace('_', ' ').toLowerCase().includes(term)
      );
    });
  });

  const statusCounts = $derived.by(() => {
    const counts = { indexed: 0, pending: 0, failed: 0 };
    for (const source of sources) counts[statusOf(source)] += 1;
    return counts;
  });

  const storedTypes = [
    'syllabus',
    'slides',
    'textbook',
    'problem_set',
    'solutions',
    'notes',
    'feedback',
    'exam',
    'video',
    'audio',
    'code'
  ] as const;

  const sourceTypeOptions = [
    { value: 'auto' as const, label: 'Auto' },
    ...storedTypes.map((value) => ({ value, label: humanize(value) }))
  ];

  const stageLabel: Record<string, string> = {
    extract_text: 'Extracting',
    ocr: 'Reading scans',
    prepare_passages: 'Preparing passages',
    publish_index: 'Publishing'
  };

  function indexingLabel(stage: string | null | undefined): string {
    if (!stage) return 'Queued';
    return stageLabel[stage] ?? 'Indexing';
  }

  function coverage(source: SourceView): string {
    const parts = [formatBytes(source.size_bytes ?? 0)];
    if (source.pages_total != null) parts.push(plural(source.pages_total, 'page'));
    if (source.chunk_count > 0) parts.push(plural(source.chunk_count, 'passage'));
    if (source.pages_empty) parts.push(`${plural(source.pages_empty, 'page')} had no text`);
    if (source.pages_low_quality) {
      const verb = source.pages_low_quality === 1 ? 'was' : 'were';
      parts.push(`${plural(source.pages_low_quality, 'page')} ${verb} hard to read`);
    }
    return parts.join(' · ');
  }

  async function uploadFiles(files: File[]) {
    if (uploading || files.length === 0) return;
    uploading = true;
    uploadError = null;
    const batch: PendingFile[] = files.map((file, index) => ({
      key: `${Date.now()}-${index}-${file.name}`,
      filename: file.name,
      position: index + 1,
      total: files.length,
      state: 'waiting'
    }));
    pendingFiles = batch;
    let uploaded = 0;
    try {
      for (let index = 0; index < files.length; index += 1) {
        const file = files[index];
        const pending = batch[index];
        pendingFiles = pendingFiles.map((item) =>
          item.key === pending.key ? { ...item, state: 'uploading' } : item
        );
        const form = new FormData();
        form.append('file', file);
        if (sourceType !== 'auto') form.append('source_type', sourceType);
        try {
          const res = await api.POST('/courses/{course_id}/sources', {
            params: { path: { course_id: courseId } },
            body: form as unknown as UploadBody,
            signal: AbortSignal.timeout(180_000)
          });
          if (res.error) throw res.error;
          uploaded += 1;
          if (uploaded === 1 && files.length > 1) void onchanged().catch(() => undefined);
        } catch (caught) {
          // Keep going: one bad file should not drop the rest of the batch.
          uploadError = files.length > 1 ? new Error(`${file.name}: ${errorText(caught)}`) : caught;
        }
        pendingFiles = pendingFiles.filter((item) => item.key !== pending.key);
      }
    } finally {
      // Picking the same file again must fire a change event again.
      if (fileInput) fileInput.value = '';
      uploading = false;
      pendingFiles = [];
      // A timed-out request can still have committed the file locally.
      void onchanged().catch(() => undefined);
    }
  }

  // A note typed or pasted here is uploaded as a Markdown file: handy on a
  // phone, or for a professor's email that was never a file.
  let noteOpen = $state(false);
  let noteTitle = $state('');
  let noteText = $state('');
  let noteError = $state('');

  async function addNote(event: SubmitEvent) {
    event.preventDefault();
    if (uploading) return;
    const draft = { title: noteTitle, text: noteText };
    const problem = noteProblem(draft);
    if (problem) {
      noteError = problem;
      return;
    }
    noteError = '';
    await uploadFiles([noteFile(draft)]);
    if (!uploadError) {
      noteTitle = '';
      noteText = '';
      noteOpen = false;
      toast('Note added. It is being indexed.');
    }
  }

  function errorText(caught: unknown): string {
    return caught instanceof Error ? caught.message : 'upload failed';
  }

  function onFilePicked() {
    void uploadFiles(Array.from(fileInput?.files ?? []));
  }

  function onDrop(event: DragEvent) {
    event.preventDefault();
    dragOver = false;
    void uploadFiles(Array.from(event.dataTransfer?.files ?? []));
  }

  async function requeue(sourceId: string) {
    if (busyId) return;
    busyId = sourceId;
    actionError = null;
    try {
      const { error: err } = await api.POST('/courses/{course_id}/sources/{source_id}/requeue', {
        params: { path: { course_id: courseId, source_id: sourceId } }
      });
      if (err) throw err;
      await onchanged();
    } catch (caught) {
      actionError = caught;
    } finally {
      busyId = null;
    }
  }

  async function reindex(sourceId: string) {
    if (busyId) return;
    menuFor = null;
    if (
      !(await confirmDialog({
        title: 'Re-extract and reindex?',
        message:
          'Extraction and embeddings are rebuilt from the original file. Older chats keep the citation text they already saved.',
        confirmLabel: 'Reindex'
      }))
    )
      return;
    if (busyId) return;
    busyId = sourceId;
    actionError = null;
    try {
      const { error: err } = await api.POST('/courses/{course_id}/sources/{source_id}/reindex', {
        params: { path: { course_id: courseId, source_id: sourceId } }
      });
      if (err) throw err;
      await onchanged();
      toast('Reindexing source with the latest extraction.');
    } catch (caught) {
      actionError = caught;
    } finally {
      busyId = null;
    }
  }

  async function setType(sourceId: string, next: string) {
    if (busyId) return;
    busyId = sourceId;
    actionError = null;
    try {
      const { error: err } = await api.PATCH('/courses/{course_id}/sources/{source_id}', {
        params: { path: { course_id: courseId, source_id: sourceId } },
        body: { source_type: next as SourceType }
      });
      if (err) throw err;
      await onchanged();
    } catch (caught) {
      actionError = caught;
    } finally {
      busyId = null;
    }
  }

  /** Save typed weeks; `null` returns the source to the inferred weeks. */
  async function setWeeks(source: SourceView, text: string | null) {
    if (busyId) return;
    let weeks: number[] | null = null;
    if (text !== null) {
      weeks = parseWeeks(text);
      if (weeks === null) {
        actionError = new Error('Weeks are numbers from 1 to 52, like "3", "2, 4" or "6-7".');
        return;
      }
      // Retyping the weeks already shown changes nothing.
      if (sameWeeks(weeks, source.weeks ?? [])) return;
    }
    busyId = source.source_id;
    actionError = null;
    try {
      const { error: err } = await api.PUT('/courses/{course_id}/sources/{source_id}/weeks', {
        params: { path: { course_id: courseId, source_id: source.source_id } },
        body: { weeks }
      });
      if (err) throw err;
      await onchanged();
    } catch (caught) {
      actionError = caught;
    } finally {
      busyId = null;
    }
  }

  async function removeSource(sourceId: string, filename: string) {
    if (
      !(await confirmDialog({
        title: 'Remove this file?',
        message: `${filename} and everything derived from it (search index, citations) are deleted from your account.`,
        confirmLabel: 'Remove',
        danger: true
      }))
    )
      return;
    if (busyId) return;
    busyId = sourceId;
    actionError = null;
    try {
      const { error: err } = await api.DELETE('/courses/{course_id}/sources/{source_id}', {
        params: { path: { course_id: courseId, source_id: sourceId } }
      });
      if (err) throw err;
      await onchanged();
      toast('File removed.');
    } catch (caught) {
      actionError = caught;
    } finally {
      busyId = null;
    }
  }

  $effect(() => {
    if (!menuFor) return;
    const close = (event: PointerEvent) => {
      if (!(event.target as Element | null)?.closest?.('[data-source-menu]')) menuFor = null;
    };
    document.addEventListener('pointerdown', close);
    return () => document.removeEventListener('pointerdown', close);
  });
</script>

<div class="flex flex-col gap-6">
  <Card title="Add material" description="Upload a syllabus, slides, notes, problem sets — anything the tutor should answer from.">
    <div class="flex flex-col gap-4 sm:flex-row sm:items-stretch">
      <div class="sm:w-52">
        <Select label="Source type" options={sourceTypeOptions} bind:value={sourceType} />
      </div>
      <div
        role="button"
        tabindex="0"
        aria-label="Upload a file"
        class={`flex flex-1 cursor-pointer items-center gap-4 rounded-xl border-2 border-dashed px-5 py-5 transition-colors ${
          dragOver ? 'border-accent bg-accent-soft' : 'border-line-strong hover:border-accent-line hover:bg-surface-2/60'
        }`}
        ondragover={(e) => {
          e.preventDefault();
          dragOver = true;
        }}
        ondragleave={() => (dragOver = false)}
        ondrop={onDrop}
        onclick={() => !uploading && fileInput?.click()}
        onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); if (!uploading) fileInput?.click(); } }}
      >
        <span class="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-surface-2 text-muted ring-1 ring-line">
          {#if uploading}<Spinner class="h-5 w-5" />{:else}<Icon name="upload-cloud" class="h-5 w-5" />{/if}
        </span>
        <div class="min-w-0">
          <p class="text-sm font-medium text-fg">
            {#if uploading}
              Uploading…
            {:else}
              Drop files here, or <span class="text-accent-text underline underline-offset-2">browse</span>
            {/if}
          </p>
          <p class="mt-0.5 text-xs text-subtle">PDF, Office, text, notebooks, code, or VTT/SRT transcripts · indexed automatically</p>
        </div>
        <input bind:this={fileInput} type="file" multiple accept=".pdf,.docx,.pptx,.xlsx,.txt,.md,.markdown,.csv,.json,.xml,.yaml,.yml,.vtt,.srt,.ipynb,.py,.js,.ts,.tsx,.jsx,.java,.c,.h,.cpp,.cc,.cs,.go,.rs,.rb,.php,.r,.sql,.sh,.tex,.html,.css" class="hidden" onchange={onFilePicked} />
      </div>
    </div>
    <div class="mt-4">
      {#if !noteOpen}
        <button
          type="button"
          class="inline-flex items-center gap-1.5 text-[13px] font-medium text-accent-text hover:underline"
          onclick={() => (noteOpen = true)}
        >
          <Icon name="sticky-note" class="h-4 w-4" /> Or paste a note
        </button>
      {:else}
        <form class="flex flex-col gap-3 rounded-xl border border-line bg-surface-2/50 p-4" onsubmit={addNote}>
          <div class="flex items-center justify-between gap-3">
            <p class="text-sm font-medium text-fg">Paste a note</p>
            <button
              type="button"
              class="rounded-lg p-1 text-muted hover:bg-surface-2 hover:text-fg"
              aria-label="Close the note form"
              onclick={() => (noteOpen = false)}
            >
              <Icon name="x" class="h-4 w-4" />
            </button>
          </div>
          <input
            bind:value={noteTitle}
            maxlength={120}
            placeholder="Title, e.g. Week 3 lecture notes"
            aria-label="Note title"
            class="h-10 rounded-lg border border-line-strong bg-surface px-3 text-sm text-fg placeholder:text-subtle focus:border-accent focus:outline-none"
          />
          <textarea
            bind:value={noteText}
            rows={7}
            maxlength={NOTE_MAX_CHARS}
            placeholder="Type or paste text: lecture notes, an announcement, a study sheet. Markdown works."
            aria-label="Note text"
            class="rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm leading-relaxed text-fg placeholder:text-subtle focus:border-accent focus:outline-none"
          ></textarea>
          {#if noteError}<p class="text-sm text-danger-text" role="alert">{noteError}</p>{/if}
          <div class="flex items-center justify-between gap-3">
            <p class="text-xs text-subtle">Saved as a Markdown file in this course, then indexed like any upload.</p>
            <Button type="submit" size="sm" loading={uploading} disabled={!noteText.trim()}>Add note</Button>
          </div>
        </form>
      {/if}
    </div>
    {#if uploadError}<div class="mt-4"><ErrorBanner error={uploadError} /></div>{/if}
    {#if statusNotice}<p class="mt-3 text-sm text-muted" role="status">{statusNotice}</p>{/if}
  </Card>

  {#if actionError}<ErrorBanner error={actionError} />{/if}

  {#if sources.length === 0 && pendingFiles.length === 0}
    <EmptyState icon="file-text" title="No sources yet" message="Upload course material above and the tutor will start answering from it." />
  {:else}
    <section class="overflow-visible rounded-2xl border border-line bg-surface shadow-card">
      <div class="flex flex-col gap-3 border-b border-line px-5 py-3.5 sm:px-6 lg:flex-row lg:items-center lg:justify-between">
        <div>
          <h2 class="text-[15px] font-semibold text-fg">Materials</h2>
          <p class="mt-0.5 text-[11px] text-subtle">
            {plural(sources.length + pendingFiles.length, 'file')} · {statusCounts.indexed} indexed
            {#if statusCounts.pending} · {statusCounts.pending} in progress{/if}
            {#if statusCounts.failed} · {statusCounts.failed} failed{/if}
          </p>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <div class="relative">
            <Icon name="search" class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-subtle" />
            <label for="source-filter" class="sr-only">Find a file</label>
            <input
              id="source-filter"
              bind:value={filter}
              type="text"
              aria-label="Find a source file"
              placeholder="Find a file…"
              class="h-8 w-40 rounded-lg border border-line bg-surface pl-8 pr-2.5 text-[12px] text-fg placeholder:text-subtle focus:border-accent focus:outline-none"
            />
          </div>
          <label for="source-status" class="sr-only">Filter by status</label>
          <select
            id="source-status"
            bind:value={statusFilter}
            class="h-8 rounded-lg border border-line bg-surface px-2 text-[12px] text-fg focus:border-accent focus:outline-none"
          >
            <option value="all">All statuses</option>
            <option value="indexed">Indexed</option>
            <option value="pending">In progress</option>
            <option value="failed">Failed</option>
          </select>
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
      </div>
      <ul class="divide-y divide-line">
        {#each pendingFiles as item (item.key)}
          <li class="flex items-center gap-4 px-5 py-3.5 sm:px-6">
            <span class="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-surface-2 text-muted ring-1 ring-line">
              <Spinner class="h-[18px] w-[18px]" />
            </span>
            <div class="min-w-0 flex-1">
              <p class="truncate text-sm font-medium text-fg">{item.filename}</p>
              <p class="mt-0.5 text-xs text-subtle">
                {item.state === 'uploading' ? `Uploading ${item.position}/${item.total}` : 'Waiting'} · {item.filename}
              </p>
            </div>
            <Badge tone="info"><Spinner class="h-3 w-3" /> {item.state === 'uploading' ? 'Uploading' : 'Waiting'}</Badge>
          </li>
        {/each}
        {#if filteredSources.length === 0 && sources.length > 0}
          <li class="px-5 py-8 text-center text-sm text-muted sm:px-6">
            No files match “{filter || statusFilter}”.{' '}
            <button
              type="button"
              onclick={() => {
                filter = '';
                statusFilter = 'all';
              }}
              class="font-medium text-accent-text hover:underline"
            >
              Show every file
            </button>
          </li>
        {/if}
        {#each filteredSources as source (source.source_id)}
          {@const pending = source.status === 'uploaded' || source.status === 'scanned'}
          <li class="flex items-center gap-4 px-5 py-3.5 sm:px-6">
            <span
              class={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ring-1 ${
                source.status === 'failed' ? 'bg-danger-soft text-danger-text ring-danger/20' : 'bg-surface-2 text-muted ring-line'
              }`}
            >
              <Icon name="file-text" class="h-[18px] w-[18px]" />
            </span>
            <div class="min-w-0 flex-1">
              <a href={`/courses/${courseId}/sources/${source.source_id}`} class="truncate text-sm font-medium text-accent-text hover:underline">{source.filename}</a>
              <p class="mt-0.5 text-xs text-subtle">{coverage(source)}</p>
              <div class="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-subtle">
                <select
                  aria-label={`Type for ${source.filename}`}
                  class="h-7 rounded-md border border-line bg-surface px-2 text-xs text-fg"
                  value={source.source_type}
                  disabled={busyId === source.source_id}
                  onchange={(event) => setType(source.source_id, event.currentTarget.value)}
                >
                  {#each storedTypes as kind (kind)}
                    <option value={kind}>{humanize(kind)}</option>
                  {/each}
                </select>
                <span class="ml-2">Week</span>
                <input
                  aria-label={`Weeks for ${source.filename}`}
                  class="h-7 w-20 rounded-md border border-line bg-surface px-2 text-xs text-fg placeholder:text-subtle"
                  placeholder="none"
                  title="Course weeks this file belongs to, like 3, 2, 4 or 6-7. Questions that name a week search these files."
                  value={formatWeeks(source.weeks ?? [])}
                  disabled={busyId === source.source_id}
                  onchange={(event) => setWeeks(source, event.currentTarget.value)}
                  onkeydown={(event) => { if (event.key === 'Enter') event.currentTarget.blur(); }}
                />
                <span>{weekOriginLabel(source.week_origin)}</span>
                {#if source.week_origin === 'user'}
                  <button
                    type="button"
                    class="text-accent-text underline-offset-2 hover:underline disabled:opacity-50"
                    disabled={busyId === source.source_id}
                    onclick={() => setWeeks(source, null)}
                  >
                    Use detected
                  </button>
                {/if}
              </div>
              {#if source.error_message}
                <p class="mt-1 text-xs text-danger-text">{source.error_message}</p>
              {/if}
              {#if source.warning}
                <p class="mt-1 text-xs text-warning-text">{source.warning}</p>
              {/if}
            </div>
            <div class="flex shrink-0 items-center gap-2">
              {#if source.status === 'failed'}
                <Button variant="secondary" size="sm" loading={busyId === source.source_id} onclick={() => requeue(source.source_id)}>
                  <Icon name="refresh" class="h-3.5 w-3.5" /> Retry
                </Button>
              {/if}
              {#if source.status === 'indexed' && source.index_stale}
                <Button variant="secondary" size="sm" loading={busyId === source.source_id} onclick={() => reindex(source.source_id)}>
                  Reindex
                </Button>
              {/if}
              {#if source.status === 'indexed' && !source.index_stale}
                <div class="relative" data-source-menu>
                  <button
                    type="button"
                    aria-label={`Actions for ${source.filename}`}
                    aria-expanded={menuFor === source.source_id}
                    onclick={() => (menuFor = menuFor === source.source_id ? null : source.source_id)}
                    class="rounded-lg p-1.5 text-subtle transition-colors hover:bg-surface-2 hover:text-fg disabled:opacity-50"
                    disabled={busyId === source.source_id}
                  >
                    <Icon name="ellipsis" class="h-4 w-4" />
                  </button>
                  {#if menuFor === source.source_id}
                    <div
                      class="absolute right-0 top-9 z-30 w-56 animate-rise overflow-hidden rounded-xl border border-line bg-surface py-1 shadow-lift"
                      role="menu"
                    >
                      <button
                        type="button"
                        role="menuitem"
                        class="flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] text-fg-soft hover:bg-surface-2"
                        onclick={() => reindex(source.source_id)}
                      >
                        Re-extract and reindex…
                      </button>
                    </div>
                  {/if}
                </div>
              {/if}
              {#if pending}
                <Badge tone="info"><Spinner class="h-3 w-3" /> {indexingLabel(source.ingestion_stage)}</Badge>
              {:else if source.status === 'indexed'}
                <Badge tone="success" dot>Indexed</Badge>
              {:else if source.status === 'failed'}
                <Badge tone="danger" dot>Failed</Badge>
              {:else}
                <Badge>{humanize(source.status)}</Badge>
              {/if}
              <button
                type="button"
                onclick={() => removeSource(source.source_id, source.filename)}
                disabled={busyId === source.source_id}
                class="rounded-lg p-1.5 text-subtle transition-colors hover:bg-danger-soft hover:text-danger-text disabled:opacity-50"
                aria-label={`Remove ${source.filename}`}
              >
                <Icon name="trash" class="h-4 w-4" />
              </button>
            </div>
          </li>
        {/each}
      </ul>
    </section>
  {/if}
</div>

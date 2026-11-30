<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import Badge from '@stacks/ui/Badge.svelte';
  import Button from '@stacks/ui/Button.svelte';
  import EmptyState from '@stacks/ui/EmptyState.svelte';
  import Icon from '@stacks/ui/Icon.svelte';
  import { formatBytes, timeAgo } from '@stacks/ui/format';
  import { api, type Schemas } from '$lib/api';
  import ProblemNotice from '$lib/components/ProblemNotice.svelte';
  import { problemFrom, type Problem } from '$lib/errors';

  // Files go to the server one at a time. Cloud storage is metered, so an
  // upload past the plan's limit stops the batch and says so (413); the
  // rest of the batch is listed as not sent.

  let { courseId, onchange }: { courseId: string; onchange?: () => void } = $props();

  type Source = Schemas['SourceView'];
  interface Upload {
    name: string;
    state: 'waiting' | 'sending' | 'sent' | 'failed' | 'skipped';
    message?: string;
  }

  let sources = $state<Source[] | null>(null);
  let uploads = $state<Upload[]>([]);
  let problem = $state<Problem | null>(null);
  let input: HTMLInputElement | undefined = $state();
  let timer: ReturnType<typeof setTimeout> | undefined;

  const working = $derived((sources ?? []).some((s) => s.status === 'uploaded' || s.status === 'scanned'));
  const uploading = $derived(uploads.some((u) => u.state === 'sending' || u.state === 'waiting'));

  async function load() {
    clearTimeout(timer);
    try {
      const { data } = await api.GET('/courses/{course_id}/sources', { params: { path: { course_id: courseId } } });
      sources = data ?? [];
    } catch (err) {
      problem = problemFrom(err);
      sources ??= [];
    }
    // Indexing runs in the background; check again while anything is in flight.
    if (working) timer = setTimeout(load, 3000);
  }

  async function send(files: FileList | null) {
    if (!files || files.length === 0 || uploading) return;
    problem = null;
    uploads = Array.from(files, (file) => ({ name: file.name, state: 'waiting' as const }));
    const list = Array.from(files);
    for (const [index, file] of list.entries()) {
      uploads[index].state = 'sending';
      try {
        await api.POST('/courses/{course_id}/sources', {
          params: { path: { course_id: courseId } },
          body: { file: '' },
          bodySerializer: () => {
            const form = new FormData();
            form.append('file', file, file.name);
            return form;
          }
        });
        uploads[index].state = 'sent';
      } catch (err) {
        const found = problemFrom(err);
        uploads[index] = { name: file.name, state: 'failed', message: found.message };
        if (found.limit) {
          problem = found;
          for (let rest = index + 1; rest < list.length; rest += 1) uploads[rest].state = 'skipped';
          break;
        }
      }
    }
    if (input) input.value = '';
    await load();
    onchange?.();
  }

  async function remove(source: Source) {
    if (!confirm(`Delete “${source.filename}”? Its passages leave this course’s answers.`)) return;
    try {
      await api.DELETE('/courses/{course_id}/sources/{source_id}', {
        params: { path: { course_id: courseId, source_id: source.source_id } }
      });
      sources = (sources ?? []).filter((s) => s.source_id !== source.source_id);
      onchange?.();
    } catch (err) {
      problem = problemFrom(err);
    }
  }

  function tone(source: Source) {
    if (source.status === 'failed') return 'danger' as const;
    if (source.status === 'indexed') return source.warning ? ('warning' as const) : ('success' as const);
    return 'info' as const;
  }

  function statusLabel(source: Source): string {
    if (source.status === 'failed') return 'Failed';
    if (source.status === 'indexed') return source.index_stale ? 'Needs reindex' : 'Ready';
    return source.ingestion_stage ? `Reading · ${source.ingestion_stage}` : 'Reading';
  }

  onMount(load);
  onDestroy(() => clearTimeout(timer));
</script>

<div class="space-y-4">
  <div class="flex flex-wrap items-center gap-3">
    <input
      bind:this={input}
      class="sr-only"
      id="source-files"
      type="file"
      multiple
      onchange={(event) => send(event.currentTarget.files)}
    />
    <Button onclick={() => input?.click()} loading={uploading}>
      <Icon name="upload-cloud" class="h-4 w-4" /> Add files
    </Button>
    <p class="text-sm text-muted">PDF, slides, documents and notes. Each file is read once, then searched for answers.</p>
  </div>

  <ProblemNotice {problem} />

  {#if uploads.length > 0}
    <ul class="space-y-1 rounded-xl border border-line bg-surface-2 p-3 text-sm" aria-label="Uploads">
      {#each uploads as upload, i (i)}
        <li class="flex items-center gap-2">
          <span class="min-w-0 flex-1 truncate text-fg-soft">{upload.name}</span>
          <span
            class="text-xs {upload.state === 'failed'
              ? 'text-danger-text'
              : upload.state === 'sent'
                ? 'text-success-text'
                : 'text-muted'}"
          >
            {upload.state === 'waiting'
              ? 'Waiting'
              : upload.state === 'sending'
                ? 'Sending…'
                : upload.state === 'sent'
                  ? 'Sent'
                  : upload.state === 'skipped'
                    ? 'Not sent'
                    : (upload.message ?? 'Failed')}
          </span>
        </li>
      {/each}
    </ul>
  {/if}

  {#if sources !== null && sources.length === 0}
    <EmptyState title="No files yet" message="Add the syllabus, lecture slides and readings. Answers only come from what is here." icon="file-text" />
  {:else if sources}
    <ul class="divide-y divide-line rounded-xl border border-line bg-surface" aria-label="Files">
      {#each sources as source (source.source_id)}
        <li class="flex items-center gap-3 px-4 py-3">
          <Icon name="file-text" class="h-4 w-4 shrink-0 text-subtle" />
          <div class="min-w-0 flex-1">
            <p class="truncate text-sm font-medium text-fg">{source.filename}</p>
            <p class="mt-0.5 text-xs text-muted">
              {source.size_bytes != null ? formatBytes(source.size_bytes) : ''}
              {#if source.pages_total}· {source.pages_total} pages{/if}
              · added {timeAgo(source.created_at)}
            </p>
            {#if source.error_message}<p class="mt-1 text-xs text-danger-text">{source.error_message}</p>{/if}
            {#if source.warning}<p class="mt-1 text-xs text-warning-text">{source.warning}</p>{/if}
          </div>
          <Badge tone={tone(source)} dot>{statusLabel(source)}</Badge>
          <button
            class="rounded-lg p-1.5 text-subtle hover:bg-surface-2 hover:text-danger-text"
            aria-label={`Delete ${source.filename}`}
            onclick={() => remove(source)}
          >
            <Icon name="trash" class="h-4 w-4" />
          </button>
        </li>
      {/each}
    </ul>
  {/if}
</div>

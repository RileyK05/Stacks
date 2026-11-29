<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { api } from '$lib/api/client';
  import type { components } from '$lib/api/schema';
  import Badge from '$lib/components/Badge.svelte';
  import Button from '$lib/components/Button.svelte';
  import ErrorBanner from '$lib/components/ErrorBanner.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import RichText from '$lib/components/RichText.svelte';
  import { toast } from '$lib/stores/toast.svelte';
  import {
    describeBrowserMode,
    filterInteractiveElements,
    formatBrowserInputToUrl,
    type CollaborationMode
  } from '$lib/utils/browser';
  import {
    actInNativeBrowser,
    closeNativeBrowser,
    getNativeBrowserState,
    nativeBrowserSupported,
    navigateNativeBrowser,
    onNativeBrowserChanged,
    openNativeBrowser,
    pinNativeBrowser,
    prepareNativeBrowserStep,
    type NativeBrowserState
  } from '$lib/utils/browserNative';

  type BrowserSnapshot = components['schemas']['BrowserSnapshot'];
  type BrowserElement = components['schemas']['BrowserElement'];
  type BrowserHistoryEntry = components['schemas']['BrowserHistoryEntry'];
  type BrowserStepResponse = components['schemas']['BrowserStepResponse'];
  type SourceType = NonNullable<components['schemas']['BrowserClipRequest']['source_type']>;

  interface StepLog {
    id: string;
    goal: string;
    action: BrowserStepResponse['action'];
    targetId: number | null;
    value: string;
    reason: string;
    message: string;
  }

  interface Props {
    courseId: string;
    onsources?: () => void;
    onopencompanion?: () => void;
  }

  interface NativePreview {
    key: string;
    attempts: number;
    loaded: boolean;
  }

  let { courseId, onsources, onopencompanion }: Props = $props();

  const nativeSupported = nativeBrowserSupported();
  const sourceTypeChoices: { value: SourceType; label: string }[] = [
    { value: 'notes', label: 'Notes' },
    { value: 'textbook', label: 'Textbook' },
    { value: 'slides', label: 'Slides' },
    { value: 'syllabus', label: 'Syllabus' },
    { value: 'problem_set', label: 'Problem set' },
    { value: 'code', label: 'Code' }
  ];
  const presets = [
    { label: 'Wikipedia', url: 'https://en.wikipedia.org/wiki/Main_Page' },
    { label: 'arXiv', url: 'https://arxiv.org/' },
    { label: 'PubMed', url: 'https://pubmed.ncbi.nlm.nih.gov/' },
    { label: 'OpenStax', url: 'https://openstax.org/subjects' }
  ];

  let urlInput = $state('https://en.wikipedia.org/wiki/Main_Page');
  let addressEdited = false;
  let historyUrls = $state<string[]>([]);
  let historyIndex = $state(-1);
  let snapshot = $state.raw<BrowserSnapshot | null>(null);
  let selection = $state('');
  let activeHighlight = $state('');
  let elementQuery = $state('');

  let clipping = $state(false);
  let connectingWork = $state(false);
  let stepping = $state(false);
  let autoRunning = $state(false);
  let cancelAuto = false;
  let takeoverRequested = $state(false);
  let error = $state<unknown>(null);

  let nativeOpen = $state(false);
  let nativePinned = $state(false);
  let pollTimer: ReturnType<typeof setInterval> | null = null;
  let syncingNative = false;
  let queuedSync: boolean | null = null;
  let nativePreview: NativePreview | null = null;
  let syncAfterStep = false;
  let nativeWindowVersion = 0;
  let inspection = $state.raw<{
    controller: AbortController;
    deadline: ReturnType<typeof setTimeout>;
    nativePage?: NativePreview;
  } | null>(null);
  let destroyed = false;
  let readerRef = $state<HTMLElement | null>(null);

  let clipSourceType = $state<SourceType>('notes');
  let connectedWorkId = $state<string | null>(null);
  let connectedWorkTitle = $state('');

  let collabMode = $state<CollaborationMode>('watching');
  let agentGoal = $state('');
  let stepLogs = $state<StepLog[]>([]);

  let modeMeta = $derived(describeBrowserMode(collabMode));
  let loadingPage = $derived(inspection !== null);
  let filteredElements = $derived(
    snapshot ? filterInteractiveElements(snapshot.elements ?? [], elementQuery) : []
  );
  let canBack = $derived(historyIndex > 0 || nativeOpen);
  let canForward = $derived((historyIndex >= 0 && historyIndex < historyUrls.length - 1) || nativeOpen);

  onMount(() => {
    if (!nativeSupported) return;
    let unlisten: (() => void) | undefined;
    void onNativeBrowserChanged(() => void syncNativeWindow()).then((dispose) => {
      if (destroyed) dispose();
      else unlisten = dispose;
    }).catch(() => {
      // Polling also covers installs where event registration is unavailable.
    });
    startPolling();
    void syncNativeWindow();
    return () => unlisten?.();
  });

  onDestroy(() => {
    destroyed = true;
    cancelAuto = true;
    cancelInspection();
    stopPolling();
  });

  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function startPolling() {
    if (!nativeSupported || pollTimer) return;
    pollTimer = setInterval(() => {
      void syncNativeWindow();
    }, 2000);
  }

  async function syncNativeWindow(refresh = false) {
    if (!nativeSupported || destroyed) return;
    queuedSync = refresh || queuedSync === true;
    if (syncingNative) return;
    syncingNative = true;
    try {
      while (!destroyed && queuedSync !== null) {
        const force = queuedSync;
        queuedSync = null;
        const version = nativeWindowVersion;
        try {
          const state = await getNativeBrowserState();
          if (!destroyed && version === nativeWindowVersion) {
            applyNativeState(state, force);
          }
        } catch (caught) {
          if (force && !destroyed) error = caught;
        }
      }
    } finally {
      syncingNative = false;
    }
  }

  function applyNativeState(state: NativeBrowserState, force: boolean) {
    nativeOpen = state.open;
    nativePinned = state.pinned;
    if (!state.open) {
      resetNativePreview();
      stopPolling();
      return;
    }
    startPolling();
    if (!/^https?:\/\//i.test(state.url)) {
      resetNativePreview();
      return;
    }
    const key = `${state.pageRevision}:${state.url}`;
    if (force || nativePreview?.key !== key) {
      nativePreview = { key, attempts: 0, loaded: false };
    }
    if (nativePreview.loaded || nativePreview.attempts >= 2 || inspection?.nativePage === nativePreview) {
      return;
    }
    if (stepping) {
      syncAfterStep = true;
      return;
    }
    nativePreview.attempts += 1;
    void inspectUrl(state.url, { navigate: false, history: null, nativePage: nativePreview });
  }

  function resetNativePreview() {
    nativePreview = null;
    if (inspection?.nativePage) cancelInspection();
  }

  function cancelInspection() {
    if (!inspection) return;
    clearTimeout(inspection.deadline);
    inspection.controller.abort();
    inspection = null;
  }

  async function cookieForPage(url: string): Promise<string | null> {
    if (!nativeOpen) return null;
    const state = await getNativeBrowserState(url).catch(() => null);
    return state?.cookie ?? null;
  }

  function showPreview(page: BrowserSnapshot, history: number | 'append' | null) {
    snapshot = page;
    if (!addressEdited) urlInput = page.url;
    activeHighlight = '';
    if (typeof history === 'number') historyIndex = history;
    else if (history === 'append' && historyUrls[historyIndex] !== page.url) {
      historyUrls = [...historyUrls.slice(0, historyIndex + 1), page.url];
      historyIndex = historyUrls.length - 1;
    }
  }

  async function inspectUrl(
    rawOrUrl: string,
    { navigate = true, history = 'append', nativePage }: {
      navigate?: boolean;
      history?: number | 'append' | null;
      nativePage?: NativePreview;
    } = {}
  ) {
    if (destroyed) return;
    const formatted = formatBrowserInputToUrl(rawOrUrl);
    if (!formatted) {
      error = new Error('Enter a valid http(s) web address or search query.');
      return;
    }
    if (navigate) addressEdited = false;
    if (!addressEdited) urlInput = formatted;

    if (navigate && nativeOpen) {
      cancelInspection();
      error = null;
      try {
        await navigateNativeBrowser(formatted);
        return;
      } catch {
        // The inspector can still load a page if the native window closes.
        if (destroyed) return;
        void syncNativeWindow();
      }
    }

    cancelInspection();
    const controller = new AbortController();
    error = null;
    const deadline = setTimeout(() => {
      if (inspection?.controller !== controller) return;
      cancelInspection();
      error = new Error('The page preview took too long to load. Try again.');
    }, 45_000);
    inspection = { controller, nativePage, deadline };
    try {
      const cookie = await cookieForPage(formatted);
      if (controller.signal.aborted) return;
      const { data, error: err } = await api.POST('/courses/{course_id}/browser/inspect', {
        signal: controller.signal,
        params: { path: { course_id: courseId } },
        body: {
          url: formatted,
          cookie,
          selection: selection.trim()
        }
      });
      if (err || !data) throw err ?? new Error('Could not load this webpage.');
      if (controller.signal.aborted) return;
      if (nativePage) nativePage.loaded = true;
      showPreview(data, history);
    } catch (caught) {
      if (!controller.signal.aborted) error = caught;
    } finally {
      clearTimeout(deadline);
      if (inspection?.controller === controller) inspection = null;
    }
  }

  async function goBack() {
    if (nativeOpen) {
      try {
        await actInNativeBrowser({ kind: 'back' });
        await syncNativeWindow();
      } catch (caught) {
        error = caught;
      }
      return;
    }
    if (historyIndex > 0) {
      const previous = historyIndex - 1;
      await inspectUrl(historyUrls[previous], { history: previous });
    }
  }

  async function goForward() {
    if (nativeOpen) {
      try {
        await actInNativeBrowser({ kind: 'forward' });
        await syncNativeWindow();
      } catch (caught) {
        error = caught;
      }
      return;
    }
    if (historyIndex >= 0 && historyIndex < historyUrls.length - 1) {
      const next = historyIndex + 1;
      await inspectUrl(historyUrls[next], { history: next });
    }
  }

  async function reloadPage() {
    if (nativeOpen) {
      try {
        await actInNativeBrowser({ kind: 'reload' });
      } catch (caught) {
        error = caught;
      }
      return;
    }
    await inspectUrl(snapshot?.url || urlInput, { history: null });
  }

  async function openBrowserWindow() {
    const target = formatBrowserInputToUrl(urlInput) || snapshot?.url || '';
    if (!target && !nativeOpen) return;
    error = null;
    try {
      await openNativeBrowser(target);
      if (destroyed) return;
      nativeWindowVersion += 1;
      startPolling();
      await syncNativeWindow();
    } catch (caught) {
      error = caught;
    }
  }

  async function toggleWindowPin() {
    if (!nativeOpen) return;
    const pinned = !nativePinned;
    try {
      await pinNativeBrowser(pinned);
      nativePinned = pinned;
    } catch (caught) {
      error = caught;
    }
  }

  async function closeBrowserWindow() {
    try {
      await closeNativeBrowser();
      nativeWindowVersion += 1;
      await syncNativeWindow();
    } catch (caught) {
      error = caught;
    }
  }

  async function clipPageToSources() {
    if (!snapshot || clipping || loadingPage) return;
    const page = snapshot;
    clipping = true;
    error = null;
    try {
      const text = page.is_pdf ? null : page.text;
      const fetchesPage = !text?.trim() || new URL(page.url).pathname.toLowerCase().endsWith('.pdf');
      const cookie = fetchesPage ? await cookieForPage(page.url) : null;
      const { data, error: err } = await api.POST('/courses/{course_id}/browser/clip', {
        params: { path: { course_id: courseId } },
        body: {
          url: page.url,
          cookie,
          title: page.title || null,
          text,
          source_type: clipSourceType
        }
      });
      if (err || !data) throw err ?? new Error('Could not save page to sources.');
      toast(`Saved "${data.filename}" to course sources.`);
      onsources?.();
    } catch (caught) {
      error = caught;
    } finally {
      clipping = false;
    }
  }

  async function connectPageToWork() {
    if (!snapshot || connectingWork || loadingPage) return;
    connectingWork = true;
    error = null;
    try {
      const { data, error: err } = await api.POST('/courses/{course_id}/browser/connect-work', {
        params: { path: { course_id: courseId } },
        body: {
          session_id: connectedWorkId,
          title: snapshot.title || snapshot.url,
          purpose: 'reference',
          snapshot: {
            ...snapshot,
            selection: selection.trim()
          }
        }
      });
      if (err || !data) throw err ?? new Error('Could not connect page to Work Companion.');
      connectedWorkId = data.session_id;
      connectedWorkTitle = data.title;
      try {
        localStorage.setItem('companion-course', courseId);
        localStorage.setItem(`companion-work:${courseId}`, data.session_id);
      } catch {
        // Ignore storage restrictions in headless contexts.
      }
      toast(`Connected "${data.title}" to Stacks Companion.`);
    } catch (caught) {
      error = caught;
    } finally {
      connectingWork = false;
    }
  }

  async function highlightOnPage(quote = selection.trim()) {
    if (!quote) return;
    activeHighlight = quote;
    if (nativeOpen && nativeSupported) {
      try {
        await actInNativeBrowser({ kind: 'highlight', value: quote });
      } catch (caught) {
        error = caught;
      }
    }
  }

  function captureInspectorSelection() {
    const sel = window.getSelection();
    if (!readerRef || !sel?.anchorNode || !readerRef.contains(sel.anchorNode)) {
      return;
    }
    const picked = sel.toString().trim();
    if (picked) {
      selection = picked.slice(0, 4000);
    }
  }

  async function clickInteractiveElement(element: BrowserElement) {
    if (element.is_submit_or_graded) {
      collabMode = 'refused';
      error = new Error(
        'Stacks blocks automated interaction with graded quiz/assignment submission controls.'
      );
      return;
    }
    if (element.href) {
      await inspectUrl(element.href);
    } else if (nativeOpen) {
      try {
        await actInNativeBrowser({
          kind: 'click',
          selector: element.selector || null
        });
      } catch (caught) {
        error = caught;
      }
    }
  }

  async function runSingleAgentStep(goal = agentGoal.trim()): Promise<BrowserStepResponse | null> {
    if (!goal || stepping) return null;
    if (!snapshot) {
      if (nativeOpen) return null;
      await inspectUrl(urlInput);
      if (!snapshot) return null;
    }
    const currentPage = snapshot;
    const nativeActions = nativeOpen;
    const wasTakenOver = takeoverRequested;
    stepping = true;
    error = null;
    collabMode = 'driving';
    try {
      const historyPayload: BrowserHistoryEntry[] = stepLogs
        .filter((entry) => entry.goal === goal)
        .slice(-4)
        .map((entry) => ({
          action: entry.action,
          target_id: entry.targetId,
          value: entry.action === 'type' ? '' : entry.value,
          reason: ''
        }));
      const cookie = nativeActions && !wasTakenOver
        ? await prepareNativeBrowserStep(currentPage.url).catch(() => null)
        : null;
      if (destroyed || (!wasTakenOver && takeoverRequested)) return null;
      const { data, error: err } = await api.POST('/courses/{course_id}/browser/step', {
        params: { path: { course_id: courseId } },
        body: {
          goal,
          snapshot: {
            ...currentPage,
            selection: selection.trim()
          },
          history: historyPayload,
          user_took_over: wasTakenOver,
          native_actions: nativeActions,
          cookie
        }
      });
      if (err || !data) throw err ?? new Error('Browser step failed.');
      if (destroyed) return null;
      if (data.clipped_source) {
        toast(`Stacks saved "${data.clipped_source.filename}" to course sources.`);
        onsources?.();
      }
      if (!wasTakenOver && takeoverRequested) return null;

      stepLogs = [
        ...stepLogs,
        {
          id: `${Date.now()}-${stepLogs.length}`,
          goal,
          action: data.action,
          targetId: data.target_id ?? null,
          value: data.value ?? '',
          reason: data.reason,
          message: data.message
        }
      ];
      collabMode = data.mode;
      takeoverRequested = false;

      if (nativeOpen && nativeSupported) {
        if (data.action === 'navigate') {
          const dest = data.snapshot?.url || data.value;
          if (dest) await navigateNativeBrowser(dest);
        } else if (data.action === 'click') {
          await actInNativeBrowser({
            kind: 'click',
            selector: data.target_selector ?? null,
            href: data.target_href ?? null
          });
        } else if (data.action === 'type') {
          await actInNativeBrowser({
            kind: 'type',
            selector: data.target_selector ?? null,
            value: data.value
          });
        } else if (data.action === 'scroll') {
          await actInNativeBrowser({
            kind: 'scroll',
            value: data.value || 'down'
          });
        } else if (data.action === 'highlight') {
          activeHighlight = data.value;
          await actInNativeBrowser({
            kind: 'highlight',
            value: data.value
          });
        } else if (data.mode === 'handed_off' || data.mode === 'refused') {
          await actInNativeBrowser({ kind: 'set_mode', value: 'paused' }).catch(() => {});
        } else if (data.mode === 'done') {
          await actInNativeBrowser({ kind: 'set_mode', value: 'watching' }).catch(() => {});
        }
      } else if (data.action === 'highlight' && data.value) {
        activeHighlight = data.value;
      }

      if (data.snapshot) showPreview(data.snapshot, 'append');
      return data;
    } catch (caught) {
      error = caught;
      collabMode = 'handed_off';
      return null;
    } finally {
      stepping = false;
      if (syncAfterStep) {
        syncAfterStep = false;
        void syncNativeWindow();
      }
    }
  }

  async function collaborateAuto() {
    const goal = agentGoal.trim();
    if (autoRunning || stepping || !goal) return;
    autoRunning = true;
    cancelAuto = false;
    takeoverRequested = false;
    try {
      for (let i = 0; i < 5; i++) {
        if (destroyed || cancelAuto) break;
        const result = await runSingleAgentStep(goal);
        if (!result || result.mode !== 'driving') break;
        await new Promise((resolve) => setTimeout(resolve, 450));
      }
    } finally {
      autoRunning = false;
    }
  }

  async function takeOverControl() {
    cancelAuto = true;
    takeoverRequested = true;
    autoRunning = false;
    collabMode = 'handed_off';
    if (nativeOpen && nativeSupported) {
      await actInNativeBrowser({ kind: 'set_mode', value: 'paused' }).catch(() => {});
    }
  }
</script>

<svelte:document onselectionchange={captureInspectorSelection} />

<div class="flex flex-col gap-4">
  <!-- Top browser address & native window bar -->
  <div class="flex flex-col gap-3 rounded-2xl border border-line bg-surface p-4 shadow-card">
    <div class="flex flex-wrap items-center gap-2">
      <div class="flex items-center gap-1">
        <Button variant="ghost" size="sm" onclick={goBack} disabled={!canBack} title="Back">
          <Icon name="chevron-left" class="h-4 w-4" />
        </Button>
        <Button variant="ghost" size="sm" onclick={goForward} disabled={!canForward} title="Forward">
          <Icon name="chevron-right" class="h-4 w-4" />
        </Button>
        <Button variant="ghost" size="sm" onclick={reloadPage} disabled={!urlInput.trim()} title="Reload page">
          <Icon name="refresh" class="h-4 w-4" />
        </Button>
      </div>

      <form
        onsubmit={(event) => {
          event.preventDefault();
          void inspectUrl(urlInput);
        }}
        class="flex min-w-[240px] flex-1 items-center gap-2"
      >
        <div class="relative flex-1">
          <Icon name="globe" class="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-subtle" />
          <input
            bind:value={urlInput}
            oninput={() => { addressEdited = true; }}
            aria-label="Web address or search query"
            placeholder="Enter URL (e.g. arxiv.org) or search the web…"
            class="h-9 w-full rounded-lg border border-line-strong bg-bg pl-9 pr-3 text-sm text-fg focus:border-accent focus:outline-none focus:ring-3 focus:ring-accent/15"
          />
        </div>
        <Button type="submit" size="sm" disabled={!urlInput.trim()}>Go</Button>
      </form>

      {#if nativeSupported}
        <div class="flex flex-wrap items-center gap-1.5">
          <Button variant="secondary" size="sm" onclick={openBrowserWindow}>
            <Icon name="globe" class="h-4 w-4" />
            {nativeOpen ? 'Focus Window' : 'Open Browser Window'}
          </Button>
          {#if nativeOpen}
            <Button
              variant={nativePinned ? 'soft' : 'ghost'}
              size="sm"
              onclick={toggleWindowPin}
              title="Keep browser window on top"
            >
              <Icon name="pin" class="h-4 w-4" />
              {nativePinned ? 'Pinned' : 'Pin'}
            </Button>
            <Button variant="ghost" size="sm" onclick={() => void syncNativeWindow(true)} title="Sync current page from window">
              <Icon name="refresh" class="h-4 w-4" />
              Sync
            </Button>
            <Button variant="ghost" size="sm" onclick={closeBrowserWindow} title="Close browser window">
              <Icon name="x" class="h-4 w-4" />
            </Button>
          {/if}
        </div>
      {/if}
    </div>

    <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
      <div class="flex flex-wrap items-center gap-1.5">
        <span class="text-subtle">Quick open:</span>
        {#each presets as preset (preset.url)}
          <button
            type="button"
            onclick={() => void inspectUrl(preset.url)}
            class="rounded-full border border-line bg-surface-2 px-2.5 py-1 text-xs font-medium text-fg hover:border-line-strong hover:bg-surface-3"
          >
            {preset.label}
          </button>
        {/each}
      </div>
      <Badge tone={modeMeta.tone} dot={modeMeta.dot}>{modeMeta.label}</Badge>
    </div>
  </div>

  {#if error}<ErrorBanner {error} />{/if}
  {#if loadingPage}<p role="status" class="text-xs text-muted">Updating page preview…</p>{/if}

  {#if snapshot?.needs_login}
    <div class="flex items-start gap-3 rounded-xl border border-warning/30 bg-warning-soft px-4 py-3 text-sm text-warning-text">
      <Icon name="key" class="mt-0.5 h-4 w-4 shrink-0" />
      <div class="flex-1">
        <p class="font-medium">Sign-in required on this site</p>
        <p class="mt-0.5 opacity-90">
          Open the native Browser Window to sign in safely (Stacks keeps cookies isolated and never sees your password), then click Sync.
        </p>
      </div>
    </div>
  {/if}

  {#if snapshot?.is_graded_page}
    <div class="flex items-start gap-3 rounded-xl border border-danger/25 bg-danger-soft px-4 py-3 text-sm text-danger-text">
      <Icon name="alert-triangle" class="mt-0.5 h-4 w-4 shrink-0" />
      <div class="flex-1">
        <p class="font-medium">Graded assessment detected</p>
        <p class="mt-0.5 opacity-90">
          {snapshot.graded_reason ?? 'Stacks is in read-only study support mode and will not answer or submit graded work.'}
        </p>
      </div>
    </div>
  {/if}

  <!-- Collaborative Human + Computer-Use Controls -->
  <div class="grid gap-4 lg:grid-cols-2">
    <!-- Human-driven collaboration -->
    <section class="flex flex-col gap-3 rounded-2xl border border-line bg-surface p-4 shadow-card">
      <div class="flex items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <Icon name="user" class="h-4 w-4 text-accent-text" />
          <h2 class="text-sm font-semibold text-fg">Human-Driven Study Tools</h2>
        </div>
        {#if snapshot}
          <span class="text-xs text-subtle">{snapshot.is_pdf ? 'PDF' : `${snapshot.text.length.toLocaleString()} chars`}</span>
        {/if}
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <select
          aria-label="Clipped source type"
          bind:value={clipSourceType}
          class="h-8 rounded-lg border border-line-strong bg-bg px-2.5 text-[13px] text-fg focus:border-accent focus:outline-none"
        >
          {#each sourceTypeChoices as opt (opt.value)}
            <option value={opt.value}>{opt.label}</option>
          {/each}
        </select>
        <Button
          variant="secondary"
          size="sm"
          onclick={clipPageToSources}
          loading={clipping}
          disabled={!snapshot || loadingPage}
        >
          <Icon name="bookmark" class="h-4 w-4" />
          Clip to Course Sources
        </Button>
        <Button
          variant="secondary"
          size="sm"
          onclick={connectPageToWork}
          loading={connectingWork}
          disabled={!snapshot || loadingPage}
        >
          <Icon name="file-text" class="h-4 w-4" />
          Send to Work Companion
        </Button>
        {#if connectedWorkId && onopencompanion}
          <Button variant="soft" size="sm" onclick={onopencompanion}>
            <Icon name="panel-right" class="h-4 w-4" />
            Open Companion
          </Button>
        {/if}
      </div>

      {#if connectedWorkTitle}
        <p class="text-xs text-success-text">
          Connected to Work Session: <span class="font-medium">{connectedWorkTitle}</span>
        </p>
      {/if}

      <div class="flex items-center gap-2">
        <input
          bind:value={selection}
          aria-label="Selected passage or quote to highlight"
          placeholder="Select text below or paste a quote to highlight / send to Work…"
          class="h-8 flex-1 rounded-lg border border-line bg-bg px-3 text-xs text-fg focus:border-accent focus:outline-none"
        />
        <Button
          variant="ghost"
          size="sm"
          onclick={() => void highlightOnPage()}
          disabled={!selection.trim()}
        >
          <Icon name="sparkles" class="h-3.5 w-3.5" />
          Highlight
        </Button>
      </div>
    </section>

    <!-- Agent Computer-Use collaboration -->
    <section class="flex flex-col gap-3 rounded-2xl border border-line bg-surface p-4 shadow-card">
      <div class="flex items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <Icon name="sparkles" class="h-4 w-4 text-accent-text" />
          <h2 class="text-sm font-semibold text-fg">Stacks Computer-Use Co-Pilot</h2>
        </div>
        <Button
          variant={collabMode === 'driving' || autoRunning ? 'danger' : 'ghost'}
          size="sm"
          onclick={takeOverControl}
          disabled={!snapshot && !autoRunning}
        >
          <Icon name="user" class="h-3.5 w-3.5" />
          Take Over / Pause
        </Button>
      </div>

      <form
        onsubmit={(event) => {
          event.preventDefault();
          void collaborateAuto();
        }}
        class="flex flex-wrap items-center gap-2"
      >
        <input
          bind:value={agentGoal}
          aria-label="Collaborative browser goal"
          placeholder="e.g. Find the ATP yield section, highlight it, and clip to sources…"
          class="h-9 min-w-[200px] flex-1 rounded-lg border border-line-strong bg-bg px-3 text-sm text-fg focus:border-accent focus:outline-none focus:ring-3 focus:ring-accent/15"
        />
        <Button
          variant="secondary"
          size="sm"
          onclick={() => void runSingleAgentStep()}
          loading={stepping && !autoRunning}
          disabled={!agentGoal.trim() || autoRunning || loadingPage || (nativeOpen && !snapshot)}
        >
          Step Once
        </Button>
        <Button
          type="submit"
          size="sm"
          loading={autoRunning}
          disabled={!agentGoal.trim() || stepping || loadingPage || (nativeOpen && !snapshot)}
        >
          Collaborate
        </Button>
      </form>

      {#if stepLogs.length > 0}
        <div class="max-h-36 space-y-1.5 overflow-y-auto rounded-xl border border-line bg-surface-2 p-2.5 text-xs">
          {#each stepLogs as entry (entry.id)}
            <div class="flex items-start gap-2">
              <span class="rounded bg-surface-3 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-fg">
                {entry.action}{entry.targetId ? ` #${entry.targetId}` : ''}
              </span>
              <div class="min-w-0 flex-1">
                <p class="font-medium text-fg">{entry.message || entry.reason}</p>
                {#if entry.value}
                  <p class="truncate text-subtle">{entry.value}</p>
                {/if}
              </div>
            </div>
          {/each}
        </div>
      {/if}
    </section>
  </div>

  <!-- Live Page Reader + Interactive Elements Split -->
  {#if snapshot}
    <div class="grid gap-4 lg:grid-cols-[minmax(0,1fr)_320px]">
      <!-- Readable Page Preview -->
      <article
        bind:this={readerRef}
        class="flex flex-col gap-3 rounded-2xl border border-line bg-surface p-5 shadow-card"
      >
        <header class="border-b border-line pb-3">
          <h3 class="font-display text-lg font-medium text-fg">{snapshot.title || snapshot.url}</h3>
          <p class="mt-0.5 truncate text-xs text-subtle">{snapshot.url}</p>
        </header>

        {#if activeHighlight}
          <div class="rounded-xl border border-warning/30 bg-warning-soft px-3.5 py-2.5 text-xs text-warning-text">
            <span class="font-semibold">Highlighted on page:</span> {activeHighlight}
          </div>
        {/if}

        <div class="max-h-[60vh] overflow-y-auto pr-1">
          <RichText text={snapshot.text || '_No readable text extracted from this page._'} />
        </div>
      </article>

      <!-- Numbered Interactive Elements -->
      <aside class="flex flex-col gap-3 rounded-2xl border border-line bg-surface p-4 shadow-card">
        <div class="flex items-center justify-between gap-2">
          <h3 class="text-sm font-semibold text-fg">Interactive Elements</h3>
          <span class="rounded-full bg-surface-3 px-2 py-0.5 text-[11px] font-semibold text-muted">
            {filteredElements.length}
          </span>
        </div>
        <div class="relative">
          <Icon name="search" class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-subtle" />
          <input
            bind:value={elementQuery}
            aria-label="Filter interactive elements"
            placeholder="Filter links & buttons…"
            class="h-8 w-full rounded-lg border border-line bg-bg pl-8 pr-2.5 text-xs text-fg focus:border-accent focus:outline-none"
          />
        </div>
        <div class="flex max-h-[54vh] flex-col gap-1.5 overflow-y-auto pr-1">
          {#if filteredElements.length === 0}
            <p class="py-6 text-center text-xs text-subtle">
              {(snapshot.elements ?? []).length === 0
                ? 'No clickable links or form controls detected on this page.'
                : 'No elements match your filter.'}
            </p>
          {:else}
            {#each filteredElements as element (element.id)}
              <button
                type="button"
                onclick={() => void clickInteractiveElement(element)}
                disabled={loadingPage}
                class={`flex items-start gap-2 rounded-lg border px-2.5 py-2 text-left text-xs transition-colors ${
                  element.is_submit_or_graded
                    ? 'border-danger/25 bg-danger-soft/50 text-danger-text'
                    : 'border-line bg-surface-2 text-fg hover:border-line-strong hover:bg-surface-3'
                }`}
              >
                <span class="shrink-0 rounded bg-surface px-1.5 py-0.5 font-mono text-[10px] font-semibold text-accent-text">
                  #{element.id}
                </span>
                <span class="min-w-0 flex-1">
                  <span class="block truncate font-medium">{element.label}</span>
                  <span class="block truncate text-[10px] text-subtle">
                    {element.tag}{element.is_submit_or_graded ? ' · graded submission blocked' : element.href ? ` · ${element.href}` : ''}
                  </span>
                </span>
              </button>
            {/each}
          {/if}
        </div>
      </aside>
    </div>
  {:else}
    <div class="flex flex-col items-center justify-center gap-3 rounded-2xl border border-dashed border-line-strong bg-surface/60 px-6 py-12 text-center">
      <Icon name="globe" class="h-8 w-8 text-accent-text" />
      <div class="max-w-md space-y-1">
        <h3 class="font-display text-lg font-medium text-fg">Collaborative Course Browser</h3>
        <p class="text-sm text-muted">
          Enter any web address or search query above, or open the native Browser Window to browse alongside Stacks, clip sources straight into your course, and ask Stacks to navigate or highlight key sections.
        </p>
      </div>
      <div class="flex flex-wrap justify-center gap-2 pt-1">
        <Button size="sm" onclick={() => void inspectUrl(urlInput)} loading={loadingPage}>
          Inspect Current URL
        </Button>
        {#if nativeSupported}
          <Button variant="secondary" size="sm" onclick={openBrowserWindow}>
            Open Native Browser Window
          </Button>
        {/if}
      </div>
    </div>
  {/if}
</div>

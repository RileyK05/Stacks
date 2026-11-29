<script lang="ts">
  import { tick } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { api } from '$lib/api/client';
  import Icon, { type IconName } from '$lib/components/Icon.svelte';
  import Monogram from '$lib/components/Monogram.svelte';
  import Spinner from '$lib/components/Spinner.svelte';
  import { dock } from '$lib/stores/assistantDock.svelte';
  import { commandPalette } from '$lib/stores/command.svelte';
  import { recentCourses } from '$lib/stores/recentCourses.svelte';
  import { toast } from '$lib/stores/toast.svelte';
  import { toggleTheme } from '$lib/stores/theme.svelte';
  import { showCompanion } from '$lib/utils/companion';
  import { timeAgo } from '$lib/utils/format';
  import {
    highlightParts,
    hitKey,
    SEARCH_KIND_ICONS,
    SEARCH_KIND_LABELS,
    SEARCH_KIND_PLURALS,
    searchHref,
    type SearchHit,
    type SearchKind
  } from '$lib/utils/search';

  interface PaletteItem {
    id: string;
    title: string;
    detail?: string;
    context?: string;
    icon: IconName;
    monogram?: string;
    hint?: string;
    updated?: string | null;
    href?: string;
    action?: () => void | Promise<void>;
  }

  interface PaletteSection {
    title: string;
    items: PaletteItem[];
  }

  interface CourseOption {
    course_id: string;
    name: string;
  }

  let input = $state<HTMLInputElement | null>(null);
  let listEl = $state<HTMLDivElement | null>(null);
  let results = $state<SearchHit[]>([]);
  let searching = $state(false);
  let searchError = $state('');
  let active = $state(0);
  let courses = $state<CourseOption[]>([]);
  let coursesLoaded = $state(false);
  let requestSeq = 0;

  let query = $derived(commandPalette.query.trim());

  $effect(() => {
    if (!commandPalette.open) return;
    void tick().then(() => input?.focus());
    api
      .GET('/courses')
      .then(({ data }) => {
        if (data) {
          courses = data.map((course) => ({ course_id: course.course_id, name: course.name }));
          coursesLoaded = true;
        }
      })
      .catch(() => {
        // The palette still searches; the course shortcuts stay empty.
      });
  });

  $effect(() => {
    void commandPalette.query;
    active = 0;
  });

  $effect(() => {
    if (!commandPalette.open) return;
    const current = commandPalette.query.trim();
    if (!current) {
      requestSeq += 1;
      results = [];
      searching = false;
      searchError = '';
      return;
    }
    const seq = ++requestSeq;
    searching = true;
    const timer = setTimeout(() => {
      api
        .GET('/search', { params: { query: { q: current, limit: 5 } } })
        .then(({ data, error }) => {
          if (seq !== requestSeq) return;
          if (error || !data) {
            results = [];
            searchError = 'Search is unavailable right now.';
          } else {
            results = data.results;
            searchError = '';
          }
        })
        .catch(() => {
          if (seq !== requestSeq) return;
          results = [];
          searchError = 'Search is unavailable right now.';
        })
        .finally(() => {
          if (seq === requestSeq) searching = false;
        });
    }, 130);
    return () => clearTimeout(timer);
  });

  $effect(() => {
    if (!commandPalette.open) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      document.body.style.overflow = previous;
    };
  });

  $effect(() => {
    if (!commandPalette.open) return;
    const node = listEl?.querySelector<HTMLElement>(`[data-palette-index="${active}"]`);
    node?.scrollIntoView({ block: 'nearest' });
  });

  const askItem = $derived.by<PaletteItem>(() => {
    const text = query;
    return text
      ? {
          id: 'ask',
          title: `Ask Stacks: “${text}”`,
          detail: 'Open the assistant with this question ready to send',
          icon: 'sparkles',
          hint: 'Ask',
          action: () => promptAssistant(text)
        }
      : { id: 'ask', title: '', icon: 'sparkles' };
  });

  const actions = $derived<PaletteItem[]>([
    {
      id: 'assistant',
      title: 'Open the Assistant',
      detail: 'One chat across every course',
      icon: 'sparkles',
      hint: 'Ctrl J',
      href: '/assistant'
    },
    {
      id: 'search-page',
      title: 'Search the whole library',
      detail: 'Browse every match in one place',
      icon: 'search',
      href: '/search'
    },
    {
      id: 'new-course',
      title: 'Create a course',
      detail: 'Start with a syllabus, slides, and notes',
      icon: 'plus',
      action: () => goto('/?new=1')
    },
    {
      id: 'companion',
      title: 'Open the companion',
      detail: 'Work beside another app or document',
      icon: 'panel-right',
      action: async () => {
        try {
          await showCompanion();
        } catch (error) {
          toast(error instanceof Error ? error.message : 'Could not open the companion.', 'error');
        }
      }
    },
    { id: 'settings', title: 'Settings', detail: 'Models, connections, and your data', icon: 'settings', href: '/settings' },
    { id: 'trash', title: 'Trash', detail: 'Restore a deleted course', icon: 'trash', href: '/trash' },
    {
      id: 'theme',
      title: 'Switch between light and dark',
      icon: 'sun',
      action: () => toggleTheme()
    }
  ]);

  const recentItems = $derived<PaletteItem[]>(
    recentCourses.items.map((course) => ({
      id: `recent:${course.id}`,
      title: course.name,
      icon: 'book',
      monogram: course.name,
      context: 'Recently opened',
      hint: timeAgo(new Date(course.visitedAt).toISOString()),
      href: `/courses/${course.id}`
    }))
  );

  const courseItems = $derived<PaletteItem[]>(
    courses
      .filter((course) => !recentCourses.items.some((recent) => recent.id === course.course_id))
      .slice(0, 8)
      .map((course) => ({
        id: `course:${course.course_id}`,
        title: course.name,
        icon: 'book',
        monogram: course.name,
        context: 'Course',
        href: `/courses/${course.course_id}`
      }))
  );

  const resultSections = $derived.by<PaletteSection[]>(() => {
    const grouped = new Map<SearchKind, PaletteItem[]>();
    for (const hit of results) {
      const item: PaletteItem = {
        id: hitKey(hit),
        title: hit.title,
        detail: hit.snippet ?? undefined,
        context: hit.course_name ?? SEARCH_KIND_LABELS[hit.kind],
        updated: hit.updated_at ?? null,
        icon: SEARCH_KIND_ICONS[hit.kind],
        href: searchHref(hit)
      };
      grouped.set(hit.kind, [...(grouped.get(hit.kind) ?? []), item]);
    }
    return [...grouped.entries()].map(([kind, items]) => ({
      title: SEARCH_KIND_PLURALS[kind],
      items
    }));
  });

  const seeAll = $derived<PaletteItem>({
    id: 'see-all',
    title: `See all results for “${query}”`,
    detail: 'Open the full search page',
    icon: 'arrow-right',
    href: `/search?q=${encodeURIComponent(query)}`
  });

  const sections = $derived.by<PaletteSection[]>(() => {
    if (!query) {
      const list: PaletteSection[] = [{ title: 'Actions', items: actions }];
      if (recentItems.length > 0) list.push({ title: 'Recently opened', items: recentItems });
      if (courseItems.length > 0) list.push({ title: 'All courses', items: courseItems });
      return list;
    }
    const list: PaletteSection[] = [{ title: 'Ask', items: [askItem] }, ...resultSections];
    if (results.length > 0) list.push({ title: 'More', items: [seeAll] });
    return list;
  });

  const items = $derived(sections.flatMap((section) => section.items));

  const offsets = $derived.by(() => {
    const map = new Map<number, number>();
    let total = 0;
    sections.forEach((section, index) => {
      map.set(index, total);
      total += section.items.length;
    });
    return map;
  });

  $effect(() => {
    if (active >= items.length) active = Math.max(0, items.length - 1);
  });

  function close() {
    commandPalette.hide();
  }

  function promptAssistant(text: string) {
    if (page.route.id === '/(app)/assistant') {
      dock.draft = text;
      return;
    }
    void dock.ask(text);
  }

  async function run(item: PaletteItem) {
    commandPalette.hide();
    if (item.href) {
      await goto(item.href);
      return;
    }
    await item.action?.();
  }

  function onKeydown(event: KeyboardEvent) {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      if (items.length > 0) active = (active + 1) % items.length;
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      if (items.length > 0) active = (active - 1 + items.length) % items.length;
    } else if (event.key === 'Enter') {
      event.preventDefault();
      const item = items[active];
      if (item) void run(item);
      else if (query) {
        promptAssistant(query);
        close();
      }
    } else if (event.key === 'Escape') {
      event.preventDefault();
      close();
    }
  }

  function onWindowKeydown(event: KeyboardEvent) {
    if (!commandPalette.open || event.key !== 'Escape') return;
    event.preventDefault();
    commandPalette.hide();
  }
</script>

<svelte:window onkeydown={onWindowKeydown} />

{#if commandPalette.open}
  <div class="fixed inset-0 z-[60] flex items-start justify-center px-3 pt-[7vh] sm:pt-[10vh]">
    <button
      type="button"
      class="absolute inset-0 bg-black/35 backdrop-blur-[2px]"
      aria-label="Close search"
      onclick={close}
    ></button>

    <div
      class="relative flex w-full max-w-[680px] animate-rise flex-col overflow-hidden rounded-2xl border border-line bg-surface shadow-pop"
      role="dialog"
      aria-modal="true"
      aria-label="Search and commands"
    >
      <div class="flex items-center gap-3 border-b border-line px-4 py-3.5">
        <Icon name="search" class="h-[18px] w-[18px] text-subtle" />
        <input
          bind:this={input}
          bind:value={commandPalette.query}
          onkeydown={onKeydown}
          type="text"
          autocomplete="off"
          spellcheck="false"
          maxlength={200}
          aria-label="Search your library or run a command"
          placeholder="Search courses, files, chats, notes, or ask anything…"
          class="min-w-0 flex-1 bg-transparent text-[15px] text-fg placeholder:text-subtle focus:outline-none"
        />
        {#if searching}
          <Spinner class="h-4 w-4 text-subtle" />
        {:else}
          <kbd class="rounded-md border border-line bg-surface-2 px-1.5 py-0.5 font-sans text-[10px] font-medium text-subtle">Esc</kbd>
        {/if}
      </div>

      <div bind:this={listEl} class="max-h-[min(62vh,520px)] overflow-y-auto px-2 py-2" role="listbox" aria-label="Search results">
        {#if searching && results.length === 0 && query}
          <div class="flex flex-col gap-1.5 px-2 py-2">
            {#each [0, 1, 2] as row (row)}
              <div class="flex items-center gap-3 rounded-xl px-2 py-2.5">
                <span class="h-8 w-8 animate-pulse rounded-lg bg-surface-2"></span>
                <span class="flex flex-1 flex-col gap-1.5">
                  <span class="h-3 w-2/5 animate-pulse rounded bg-surface-2"></span>
                  <span class="h-2.5 w-3/5 animate-pulse rounded bg-surface-2"></span>
                </span>
              </div>
            {/each}
          </div>
        {:else if searchError && query}
          <p class="px-3 py-3 text-[13px] text-danger-text">{searchError}</p>
        {/if}

        {#each sections as section, sectionIndex (section.title)}
          {#if section.items.length > 0}
            <div class="px-2 pb-1 pt-2">
              <p class="px-1.5 text-[10px] font-semibold uppercase tracking-[0.13em] text-subtle">{section.title}</p>
            </div>
            {#each section.items as item, itemIndex (item.id)}
              {@const index = (offsets.get(sectionIndex) ?? 0) + itemIndex}
              <button
                type="button"
                role="option"
                aria-selected={index === active}
                data-palette-index={index}
                onclick={() => void run(item)}
                onmouseenter={() => (active = index)}
                class={`flex w-full items-start gap-3 rounded-xl px-2.5 py-2.5 text-left transition-colors ${
                  index === active ? 'bg-accent-soft' : 'hover:bg-surface-2'
                }`}
              >
                {#if item.monogram}
                  <Monogram name={item.monogram} size="sm" class="mt-0.5" />
                {:else}
                  <span
                    class={`mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg ${
                      index === active
                        ? 'bg-surface text-accent-text shadow-card ring-1 ring-accent-line/60'
                        : 'bg-surface-2 text-muted ring-1 ring-line'
                    }`}
                  >
                    <Icon name={item.icon} class="h-4 w-4" />
                  </span>
                {/if}
                <span class="min-w-0 flex-1">
                  <span class="flex items-center gap-2">
                    <span class={`min-w-0 truncate text-[13.5px] font-medium ${index === active ? 'text-fg' : 'text-fg-soft'}`}>
                      {#each highlightParts(item.title, query) as part, partIndex (partIndex)}
                        {#if part.match}<mark class="rounded-[2px] bg-surface px-0.5 text-accent-text">{part.text}</mark>{:else}{part.text}{/if}
                      {/each}
                    </span>
                    {#if item.hint}
                      <span class="ml-auto shrink-0 rounded-md border border-line bg-surface/70 px-1.5 py-0.5 font-mono text-[10px] text-subtle">{item.hint}</span>
                    {/if}
                  </span>
                  {#if item.detail}
                    <span class="mt-0.5 line-clamp-2 text-[12px] leading-relaxed text-muted">
                      {#each highlightParts(item.detail, query) as part, partIndex (partIndex)}
                        {#if part.match}<mark class="rounded-[2px] bg-accent-soft px-0.5 text-accent-text">{part.text}</mark>{:else}{part.text}{/if}
                      {/each}
                    </span>
                  {/if}
                  {#if item.context || item.updated}
                    <span class="mt-1 flex items-center gap-2 text-[11px] text-subtle">
                      {#if item.context}<span class="truncate">{item.context}</span>{/if}
                      {#if item.updated}<span class="shrink-0">{timeAgo(item.updated)}</span>{/if}
                    </span>
                  {/if}
                </span>
                {#if index === active}
                  <Icon name="corner-down-left" class="mt-1 h-3.5 w-3.5 shrink-0 text-subtle" />
                {/if}
              </button>
            {/each}
          {/if}
        {/each}

        {#if query && !searching && !searchError && results.length === 0}
          <div class="mx-2 my-2 flex flex-col items-center rounded-xl border border-dashed border-line-strong px-4 py-6 text-center">
            <span class="flex h-9 w-9 items-center justify-center rounded-xl bg-surface-2 text-muted ring-1 ring-line">
              <Icon name="search" class="h-4 w-4" />
            </span>
            <p class="mt-2.5 text-[13px] font-medium text-fg">Nothing in your library matches “{query}”</p>
            <p class="mt-1 max-w-sm text-[12px] leading-relaxed text-muted">Try a file name, a topic from your notes, or ask the assistant instead.</p>
          </div>
        {/if}

        {#if !query && courses.length === 0 && coursesLoaded}
          <p class="px-3 py-2 text-[12px] text-subtle">Create a course to start building your library.</p>
        {/if}
      </div>

      <div class="flex items-center justify-between gap-3 border-t border-line bg-surface-2/50 px-4 py-2.5 text-[11px] text-subtle">
        <span class="flex items-center gap-3">
          <span class="inline-flex items-center gap-1"><kbd class="rounded border border-line bg-surface px-1 font-sans">↑</kbd><kbd class="rounded border border-line bg-surface px-1 font-sans">↓</kbd> navigate</span>
          <span class="inline-flex items-center gap-1"><kbd class="rounded border border-line bg-surface px-1 font-sans">↵</kbd> open</span>
        </span>
        <span class="inline-flex items-center gap-1"><Icon name="command" class="h-3 w-3" /> K anywhere · Esc closes</span>
      </div>
    </div>
  </div>
{/if}

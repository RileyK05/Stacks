<script lang="ts">
  import { onDestroy } from 'svelte';
  import { api } from '$lib/api/client';
  import type { components } from '$lib/api/schema';

  type GraphNode = components['schemas']['GraphNodeOut'];

  let { courseId, sourceId }: { courseId: string; sourceId: string } = $props();
  let graph = $state<components['schemas']['CourseGraphOut'] | null>(null);
  let unavailable = $state(false);
  let requested = false;
  let alive = true;
  onDestroy(() => { alive = false; });

  // Fetched the first time the outline is opened: most visits to a source
  // never open it, and a long source has hundreds of passages.
  function load(event: Event) {
    if (requested || !(event.currentTarget as HTMLDetailsElement).open) return;
    requested = true;
    void api.GET('/courses/{course_id}/graph', {
      params: { path: { course_id: courseId }, query: { source_ids: [sourceId] } }
    }).then(({ data, error }) => {
      if (alive) {
        graph = data ?? null;
        unavailable = !!error;
      }
    }).catch(() => { if (alive) unavailable = true; });
  }

  // One pass over nodes and edges instead of a scan per passage: the
  // template used to filter every edge for every passage (passages × edges).
  let index = $derived.by(() => {
    const byId = new Map<string, GraphNode>();
    const children = new Map<string, GraphNode[]>();
    const roots: GraphNode[] = [];
    const related = new Map<string, GraphNode[]>();
    const add = (map: Map<string, GraphNode[]>, key: string, node: GraphNode) => {
      const list = map.get(key);
      if (list) list.push(node);
      else map.set(key, [node]);
    };
    for (const node of graph?.nodes ?? []) byId.set(node.id, node);
    for (const node of graph?.nodes ?? []) {
      if (node.parent_id) add(children, node.parent_id, node);
      else roots.push(node);
    }
    for (const edge of graph?.edges ?? []) {
      if (edge.kind !== 'similar') continue;
      const a = byId.get(edge.source);
      const b = byId.get(edge.target);
      if (!a || !b) continue;
      add(related, a.id, b);
      add(related, b.id, a);
    }
    return { roots, children, related };
  });
</script>

{#snippet branch(node: GraphNode)}
  {#if node.kind === 'passage'}
    {@const related = index.related.get(node.id) ?? []}
    <li class="py-1">
      <a href={`/courses/${courseId}/sources/${sourceId}?chunk=${node.id}`}
        data-sveltekit-reload class="text-sm text-accent-text hover:underline">{node.label}</a>
      {#if related.length}
        <details class="mt-1 text-xs text-muted">
          <summary class="cursor-pointer">Related passages · suggested connections</summary>
          <ul class="pl-4">
            {#each related as target (target.id)}
              <li><a data-sveltekit-reload href={`/courses/${courseId}/sources/${sourceId}?chunk=${target.id}`} class="hover:underline">{target.label}</a></li>
            {/each}
          </ul>
        </details>
      {/if}
    </li>
  {:else}
    <li>
      <details>
        <summary class="cursor-pointer py-1 text-sm font-medium">
          {node.label}
          {#if node.origin === 'inference'}<span class="text-xs font-normal text-muted"> · inferred heading</span>{/if}
        </summary>
        <ul class="border-l border-line pl-4">
          {#each index.children.get(node.id) ?? [] as child (child.id)}
            {@render branch(child)}
          {/each}
        </ul>
      </details>
    </li>
  {/if}
{/snippet}

<details class="rounded-xl border border-line bg-surface p-4 text-fg-soft" ontoggle={load}>
  <summary class="cursor-pointer text-sm font-semibold">Browse source passages</summary>
  {#if unavailable}
    <p class="mt-2 text-sm text-muted">The passage outline could not be loaded.</p>
  {:else if graph}
    <ul class="mt-2">
      {#each index.roots as node (node.id)}
        {@render branch(node)}
      {/each}
    </ul>
    {#if !graph.nodes?.length}<p class="mt-2 text-sm text-muted">This source has no indexed passages yet.</p>{/if}
  {:else}
    <p class="mt-2 text-sm text-muted">Loading passages…</p>
  {/if}
</details>

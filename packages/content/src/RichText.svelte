<script module lang="ts">
  let renderer: Promise<typeof import('./render')> | undefined;
  const loadRenderer = () => (renderer ??= import('./render'));
</script>

<script lang="ts">
  import 'katex/dist/katex.min.css';
  import type { CitationTitle } from './render';

  interface Props {
    text: string;
    class?: string;
    sources?: readonly CitationTitle[];
  }

  let { text, class: className = '', sources = [] }: Props = $props();
</script>

<div class="prose prose-sm max-w-none break-words text-fg-soft {className}">
  {#snippet plainText()}
    <div class="whitespace-pre-wrap">{text}</div>
  {/snippet}
  {#await loadRenderer()}
    {@render plainText()}
  {:then { linkCitationTitles, renderRichText }}
    {@const html = renderRichText(linkCitationTitles(text, sources))}
    {#if html === null}
      {@render plainText()}
    {:else}
      {@html html}
    {/if}
  {:catch}
    {@render plainText()}
  {/await}
</div>

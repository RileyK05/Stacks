<script lang="ts">
  import Icon from '@stacks/ui/Icon.svelte';
  import type { AssistantChats } from '$lib/stores/assistant.svelte';
  import { toast } from '$lib/stores/toast.svelte';
  import { KIND_TEXT, PERMISSION_TEXT, toolIcon, toolName, type Permission, type ToolKind } from '$lib/utils/assistant';

  let { chats }: { chats: AssistantChats } = $props();
  let capabilities = $derived(chats.capabilities);
  let open = $state(false);
  let saving = $state<string | null>(null);
  let writers = $derived((capabilities?.tools ?? []).filter((t) => t.permission));

  async function choose(tool: string, policy: Permission) {
    saving = tool;
    try {
      await chats.setPermission(tool, policy);
    } catch {
      toast('Could not save that setting.', 'error');
    } finally {
      saving = null;
    }
  }

  const order: ToolKind[] = ['reads', 'material', 'writes', 'hands_off'];
  let groups = $derived(
    order
      .map((kind) => ({ kind, tools: (capabilities?.tools ?? []).filter((t) => t.kind === kind) }))
      .filter((group) => group.tools.length > 0)
  );
</script>

<section class="rounded-2xl border border-line bg-surface p-4 shadow-card">
  <button type="button" class="flex w-full items-center gap-2 text-left" aria-expanded={open} onclick={() => (open = !open)}>
    <Icon name="info" class="h-4 w-4 text-accent-text" />
    <span class="text-[13px] font-semibold text-fg">How the assistant works</span>
    <Icon name="chevron-down" class={`ml-auto h-4 w-4 text-subtle transition-transform ${open ? 'rotate-180' : ''}`} />
  </button>
  <p class="mt-1 text-xs leading-relaxed text-muted">
    It plans a reply in a few small steps, using tools on your own data. Every reply shows which tools it used.
  </p>

  {#if writers.length > 0}
    <h3 class="mt-4 text-[11px] font-semibold uppercase tracking-wide text-subtle">What it may change</h3>
    <ul class="mt-1.5 flex flex-col gap-1.5">
      {#each writers as tool (tool.name)}
        <li class="flex items-center gap-2 text-xs">
          <Icon name={toolIcon(tool.name)} class="h-3.5 w-3.5 shrink-0 text-subtle" />
          <label for={`permission-${tool.name}`} class="min-w-0 flex-1 truncate font-medium text-fg-soft" title={tool.explain}>{toolName(tool.name)}</label>
          <select
            id={`permission-${tool.name}`}
            value={tool.permission}
            disabled={saving === tool.name}
            onchange={(event) => choose(tool.name, (event.currentTarget as HTMLSelectElement).value as Permission)}
            class="rounded-md border border-line bg-surface px-1.5 py-1 text-xs text-fg focus:border-accent focus:outline-none disabled:opacity-60"
          >
            {#each Object.entries(PERMISSION_TEXT) as [value, label] (value)}
              <option {value}>{label}</option>
            {/each}
          </select>
        </li>
      {/each}
    </ul>
    <p class="mt-1.5 text-xs leading-relaxed text-subtle">After it reads your course files, it always asks first: text in a file can suggest a change, never make one.</p>
  {/if}

  {#if open && capabilities}
    <ol class="mt-3 flex flex-col gap-2 text-xs leading-relaxed text-muted">
      <li class="flex gap-2"><span class="font-mono text-accent-text">1</span> It reads your notes, your courses and what is due next. Simple requests need nothing more.</li>
      <li class="flex gap-2">
        <span class="font-mono text-accent-text">2</span>
        It can call up to {capabilities.max_calls_per_step} tools at once, for at most {capabilities.max_steps} rounds, then it must reply.
      </li>
      <li class="flex gap-2"><span class="font-mono text-accent-text">3</span> Facts about a course come from your files, cited. Deadlines and grades come only from your courses.</li>
    </ol>

    {#each groups as group (group.kind)}
      <h3 class="mt-4 text-[11px] font-semibold uppercase tracking-wide text-subtle">{KIND_TEXT[group.kind].label}</h3>
      <p class="mt-0.5 text-xs text-muted">{KIND_TEXT[group.kind].detail}</p>
      <ul class="mt-1.5 flex flex-col gap-1">
        {#each group.tools as tool (tool.name)}
          <li class="flex items-start gap-2 text-xs">
            <Icon name={toolIcon(tool.name)} class="mt-px h-3.5 w-3.5 shrink-0 text-subtle" />
            <span><span class="font-medium text-fg-soft">{toolName(tool.name)}</span> <span class="text-muted">— {tool.explain}</span></span>
          </li>
        {/each}
      </ul>
    {/each}

    <p class="mt-4 rounded-lg bg-surface-2 px-3 py-2 text-xs leading-relaxed text-muted">
      <Icon name="lock" class="mr-1 inline h-3.5 w-3.5 align-[-2px] text-subtle" />
      It runs on your plan’s model, or on your own key if you added one. It only reads your account’s courses, and it never writes graded work for you.
    </p>
  {/if}
</section>

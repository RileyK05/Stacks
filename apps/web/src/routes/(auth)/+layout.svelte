<script lang="ts">
  let { children } = $props();
</script>

<main class="flex min-h-screen flex-col items-center justify-center bg-bg px-4 py-12">
  <a href="/" class="mb-8 font-display text-3xl font-semibold tracking-tight text-fg">Stacks</a>
  <div class="w-full max-w-sm rounded-2xl border border-line bg-surface p-6 shadow-sm sm:p-8">
    {@render children()}
  </div>
  <p class="mt-6 max-w-sm text-center text-xs text-subtle">
    Study from your own course material. Answers cite the pages they came from.
  </p>
</main>

<script lang="ts">
  import '@fontsource-variable/inter';
  import '@fontsource-variable/fraunces/opsz.css';
  import '$lib/theme.svelte';
  import '../app.css';

  let { children } = $props();
</script>

{@render children()}

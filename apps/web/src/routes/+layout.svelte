<script lang="ts">
  import '@fontsource-variable/inter';
  import '@fontsource-variable/fraunces/opsz.css';
  import '@fontsource-variable/fraunces/opsz-italic.css';
  import '@fontsource-variable/jetbrains-mono';
  import ConfirmHost from '$lib/components/ConfirmHost.svelte';
  import Toaster from '$lib/components/Toaster.svelte';
  import '$lib/stores/theme.svelte';
  import '../app.css';

  let { children } = $props();
</script>

{@render children()}
<Toaster />
<ConfirmHost />

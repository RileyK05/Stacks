// Pre-paint theme (mirrors src/lib/theme.svelte.ts) so dark-mode users never
// see a light flash. A file, not an inline script, so the page's CSP stays
// 'self' plus SvelteKit's own hashes.
try {
  var stored = localStorage.getItem('theme');
  var dark = stored ? stored === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
  document.documentElement.classList.toggle('dark', dark);
} catch (e) {}

import adapter from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

/** @type {import('@sveltejs/kit').Config} */
const config = {
  preprocess: vitePreprocess(),
  kit: {
    // A static SPA served by the web API process at `/` (DE-05). Every
    // unknown path gets index.html and the client router takes over.
    adapter: adapter({ fallback: 'index.html' }),
    // The page's script policy, written as a <meta> tag with hashes of
    // SvelteKit's own inline scripts. The server adds frame-ancestors (a
    // meta tag can't). Inline styles stay allowed for KaTeX and Svelte
    // transitions; scripts never run from model output (DOMPurify).
    csp: {
      mode: 'hash',
      directives: {
        'default-src': ['self'],
        'script-src': ['self'],
        'style-src': ['self', 'unsafe-inline'],
        'img-src': ['self', 'data:', 'blob:'],
        'font-src': ['self', 'data:'],
        'connect-src': ['self'],
        'object-src': ['none'],
        'base-uri': ['self'],
        'form-action': ['self']
      }
    }
  }
};

export default config;

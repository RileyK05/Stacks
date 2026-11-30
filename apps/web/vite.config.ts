import { sveltekit } from '@sveltejs/kit/vite';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig } from 'vite';

// In development the page and the API are still one origin: Vite serves
// the app and forwards /api to the web API (uvicorn, see README), so
// cookies, CSRF and the SameSite rules behave exactly as in production.
const proxyTarget = process.env.API_PROXY_TARGET ?? 'http://localhost:8001';

export default defineConfig({
  plugins: [tailwindcss(), sveltekit()],
  server: {
    port: 5174,
    strictPort: true,
    proxy: { '/api': { target: proxyTarget, changeOrigin: false } }
  }
});

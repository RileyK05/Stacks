import { createApiClient } from '@stacks/api-client/client';
import { APP_TOKEN_HEADER, apiBase, appToken, backendConnected, backendGeneration } from '$lib/api/backend';
import { logRequest } from '$lib/stores/debug.svelte';
import type { paths } from './schema';

// The desktop's API client: the shared factory (packages/api-client) with the
// desktop's credentials, the per-launch app token from the Tauri shell, and
// its debug panel's request log.
export const api = createApiClient<paths>({
  baseUrl: apiBase,
  generation: backendGeneration,
  ready: backendConnected,
  authorize(request) {
    const token = appToken();
    if (token) request.headers.set(APP_TOKEN_HEADER, token);
  },
  log: logRequest
});

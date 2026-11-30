import createClient, { type Middleware } from 'openapi-fetch';
import { ApiError } from './errors';

// One API client, two ways to authenticate. The desktop app echoes its
// per-launch app token; the web app relies on its session cookie and echoes
// the CSRF cookie on every state-changing request. Everything else (the
// request log, turning every failure into an ApiError, rebuilding the
// client when the backend moves) is the same, so it lives here once.

export interface RequestLog {
  method: string;
  path: string;
  status: number;
  durationMs: number;
  errorKind: string | null;
  errorMessage: string | null;
}

export interface ApiClientOptions {
  /** Where the API lives right now ('' while unknown). */
  baseUrl: () => string;
  /** Changes whenever the backend connection is replaced. */
  generation?: () => number;
  /** False while the backend is unreachable: requests fail fast. */
  ready?: () => boolean;
  /** Adds the edition's credentials to a request. */
  authorize?: (request: Request) => void;
  /** Sees every request's outcome (the desktop's debug panel). */
  log?: (entry: RequestLog) => void;
  /** fetch's credentials mode; the web app uses its same-origin cookies. */
  credentials?: RequestCredentials;
  /** Replaces fetch: the web app's renews an expired session and retries. */
  fetch?: (request: Request) => Promise<Response>;
}

function requestPath(request: Request): string {
  const url = new URL(request.url);
  return url.pathname + url.search;
}

export function createApiClient<Paths extends {}>(options: ApiClientOptions) {
  type Client = ReturnType<typeof createClient<Paths>>;
  const startTimes = new WeakMap<Request, number>();
  const log = options.log ?? (() => {});

  const middleware: Middleware = {
    async onRequest({ request }) {
      if (options.ready && !options.ready()) {
        throw new ApiError(
          0,
          'The backend is reconnecting. Wait for the connection to recover, then retry.',
          'unavailable'
        );
      }
      startTimes.set(request, performance.now());
      options.authorize?.(request);
      return request;
    },
    async onResponse({ request, response }) {
      const durationMs = Math.round(performance.now() - (startTimes.get(request) ?? performance.now()));
      if (response.ok) {
        log({
          method: request.method,
          path: requestPath(request),
          status: response.status,
          durationMs,
          errorKind: null,
          errorMessage: null
        });
        return response;
      }
      const error = await ApiError.fromResponse(response.clone());
      log({
        method: request.method,
        path: requestPath(request),
        status: response.status,
        durationMs,
        errorKind: error.kind,
        errorMessage: error.message
      });
      throw error;
    }
  };

  let raw: Client | null = null;
  let rawBase = '';
  let rawGeneration = -1;

  function client(): Client {
    const baseUrl = options.baseUrl();
    const generation = options.generation?.() ?? 0;
    if (raw === null || rawBase !== baseUrl || rawGeneration !== generation) {
      rawBase = baseUrl;
      rawGeneration = generation;
      raw = createClient<Paths>({ baseUrl, credentials: options.credentials, fetch: options.fetch });
      raw.use(middleware);
    }
    return raw;
  }

  // Fetch-level failures (server down, DNS, CORS) never reach the middleware
  // chain, so convert them here: every caller can rely on ApiError alone.
  function wrap<Args extends unknown[], Return>(fn: (...args: Args) => Promise<Return>) {
    return async (...args: Args): Promise<Return> => {
      try {
        return await fn(...args);
      } catch (err) {
        if (err instanceof ApiError) throw err;
        const networkError = ApiError.fromNetworkError(err);
        if (typeof args[0] === 'string') {
          const init = args[1] as { method?: string } | undefined;
          log({
            method: init?.method ?? 'GET',
            path: args[0],
            status: 0,
            durationMs: 0,
            errorKind: networkError.kind,
            errorMessage: networkError.message
          });
        }
        throw networkError;
      }
    };
  }

  return new Proxy({} as Client, {
    get(_target, prop) {
      const target = client();
      const value = Reflect.get(target, prop, target);
      return typeof value === 'function' ? wrap(value.bind(target)) : value;
    }
  });
}

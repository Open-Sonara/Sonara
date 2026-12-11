import { ApiError, apiErrorFromResponse } from "./errors";
import { CSRF_HEADER, getCsrfToken, setCsrfToken } from "./csrf";

export const API_BASE = "/api/v1";

export type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
export type QueryValue = string | number | boolean | null | undefined | readonly (string | number)[];

export interface RequestOptions {
  method?: HttpMethod;
  body?: unknown;
  query?: Record<string, QueryValue>;
  signal?: AbortSignal;
  /** Do not trigger the global "signed out" handler on 401 for this call. */
  skipAuthRedirect?: boolean;
  /** Let the request outlive the page (pagehide reports). */
  keepalive?: boolean;
  /** Multipart body (file uploads); the browser sets the Content-Type boundary. */
  formData?: FormData;
  /**
   * Sonara Vault (Phase 40): a change that must be protected first can answer `409 protection_pending` while a job
   * makes that protection; the request is then sent again (every few seconds, for about three minutes) until it
   * goes through or fails another way. Sending it again is safe: the server recognizes the same request and reuses
   * the protection it made. `false` answers the 409 at once (uploads and `keepalive` requests never wait).
   */
  waitForProtection?: boolean;
}

const UNSAFE_METHODS = new Set<HttpMethod>(["POST", "PUT", "PATCH", "DELETE"]);

/**
 * Paths whose 401 is an expected answer rather than "your session ended":
 * `/auth/me` answers "not signed in" during gating.
 */
const AUTH_REDIRECT_EXEMPT_PATHS = new Set(["/auth/me"]);

/** 401 codes that describe the request, not the session (wrong password). */
const AUTH_REDIRECT_EXEMPT_CODES = new Set(["invalid_credentials", "two_factor_required", "invalid_code", "challenge_expired"]);

export type UnauthorizedHandler = (error: ApiError, path: string) => void;

/** The pauses between sending a request again while its protection is being made (about three minutes in all). */
export const PROTECTION_RETRY_DELAYS_MS: readonly number[] = [1000, 2000, 3000, 5000, 5000, 10_000, 10_000, 15_000, 15_000, 30_000, 30_000, 30_000, 30_000];

function pause(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    function onAbort() {
      clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    }
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/** True for the answer every non-admin request gets while maintenance mode is on. */
export function isMaintenanceError(status: number, code: string | undefined): boolean {
  return status === 503 && code === "maintenance";
}

let maintenanceHandler: ((message: string) => void) | null = null;

/** Registers the handler for `503 maintenance` answers (the app shows a maintenance screen). */
export function setMaintenanceHandler(handler: ((message: string) => void) | null): () => void {
  maintenanceHandler = handler;
  return () => {
    if (maintenanceHandler === handler) maintenanceHandler = null;
  };
}

let unauthorizedHandler: UnauthorizedHandler | null = null;

/** Registers the global handler for expired/missing sessions. Returns an unsubscribe function. */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): () => void {
  unauthorizedHandler = handler;
  return () => {
    if (unauthorizedHandler === handler) unauthorizedHandler = null;
  };
}

export function buildUrl(path: string, query?: Record<string, QueryValue>): string {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  let url = `${API_BASE}${normalized}`;
  if (query) {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value === undefined || value === null || value === "") continue;
      // Arrays become repeated parameters (?ids=a&ids=b).
      if (Array.isArray(value)) for (const item of value) params.append(key, String(item));
      else params.append(key, String(value));
    }
    const qs = params.toString();
    if (qs) url += `?${qs}`;
  }
  return url;
}

async function parseBody(response: Response): Promise<unknown> {
  if (response.status === 204 || response.status === 205) return undefined;
  const text = await response.text();
  if (!text) return undefined;
  const contentType = response.headers.get("Content-Type") ?? "";
  if (contentType.includes("json")) {
    try {
      return JSON.parse(text);
    } catch {
      return text;
    }
  }
  return text;
}

function rememberCsrf(data: unknown): void {
  if (data && typeof data === "object" && "csrf_token" in data) {
    const token = (data as { csrf_token?: unknown }).csrf_token;
    if (typeof token === "string" && token) setCsrfToken(token);
  }
}

async function send(path: string, options: RequestOptions): Promise<Response> {
  const method = options.method ?? "GET";
  const headers: Record<string, string> = { Accept: "application/json" };
  if (options.body !== undefined && !options.formData) headers["Content-Type"] = "application/json";
  if (UNSAFE_METHODS.has(method)) {
    const token = getCsrfToken();
    if (token) headers[CSRF_HEADER] = token;
  }
  try {
    return await fetch(buildUrl(path, options.query), {
      method,
      headers,
      credentials: "same-origin",
      cache: "no-store",
      body: options.formData ?? (options.body === undefined ? undefined : JSON.stringify(options.body)),
      signal: options.signal,
      keepalive: options.keepalive,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError({
      status: 0,
      code: "network_error",
      message: "Could not reach the Sonara server. Check your connection and try again.",
    });
  }
}

/** Refreshes the in-memory CSRF token from `/auth/me`. Returns true when a token was obtained. */
async function refreshCsrfToken(): Promise<boolean> {
  try {
    const response = await send("/auth/me", { method: "GET" });
    if (!response.ok) return false;
    const data = await parseBody(response);
    rememberCsrf(data);
    return Boolean(data && typeof data === "object" && "csrf_token" in data);
  } catch {
    return false;
  }
}

/**
 * Performs a JSON request against `/api/v1`. Resolves with the parsed body
 * (`undefined` for 204) or throws an {@link ApiError}.
 */
export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? "GET";
  const retries = UNSAFE_METHODS.has(method) && options.waitForProtection !== false && !options.formData && !options.keepalive ? PROTECTION_RETRY_DELAYS_MS : [];
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await requestOnce<T>(path, options, method);
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 409 || error.code !== "protection_pending" || attempt >= retries.length) throw error;
      await pause(retries[attempt] ?? 0, options.signal);
    }
  }
}

async function requestOnce<T>(path: string, options: RequestOptions, method: HttpMethod): Promise<T> {
  let response = await send(path, options);

  // A stale in-memory token (e.g. the session was rotated in another tab):
  // fetch the current one once and retry.
  if (response.status === 403 && UNSAFE_METHODS.has(method)) {
    const peek = await parseBody(response.clone());
    const code = (peek as { error?: { code?: unknown } } | undefined)?.error?.code;
    if (code === "csrf_failed" && (await refreshCsrfToken())) {
      response = await send(path, options);
    }
  }

  const data = await parseBody(response);

  if (!response.ok) {
    const error = apiErrorFromResponse(response.status, data, response.headers);
    if (
      response.status === 401 &&
      !options.skipAuthRedirect &&
      !AUTH_REDIRECT_EXEMPT_PATHS.has(path) &&
      !AUTH_REDIRECT_EXEMPT_CODES.has(error.code)
    ) {
      unauthorizedHandler?.(error, path);
    }
    if (isMaintenanceError(response.status, error.code)) maintenanceHandler?.(error.message);
    throw error;
  }

  rememberCsrf(data);
  return data as T;
}

export const api = {
  get: <T>(path: string, options?: Omit<RequestOptions, "method" | "body">) =>
    apiRequest<T>(path, { ...options, method: "GET" }),
  post: <T>(path: string, body?: unknown, options?: Omit<RequestOptions, "method" | "body">) =>
    apiRequest<T>(path, { ...options, method: "POST", body }),
  put: <T>(path: string, body?: unknown, options?: Omit<RequestOptions, "method" | "body">) =>
    apiRequest<T>(path, { ...options, method: "PUT", body }),
  patch: <T>(path: string, body?: unknown, options?: Omit<RequestOptions, "method" | "body">) =>
    apiRequest<T>(path, { ...options, method: "PATCH", body }),
  delete: <T>(path: string, options?: Omit<RequestOptions, "method" | "body">) =>
    apiRequest<T>(path, { ...options, method: "DELETE" }),
};

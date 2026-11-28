/**
 * A small, typed client for the Sonara REST API (`/api/v1`). Works in Node 20+ and browsers (global `fetch`).
 *
 * ```ts
 * const sonara = new SonaraClient("https://music.example.org", { apiKey: "snr_…" });
 * for await (const track of sonara.paginate("tracks")) console.log(track.title);
 * ```
 */

export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
export type Params = Record<string, string | number | boolean | string[] | null | undefined>;

/** An error answer: `status`, `code` (e.g. `validation_error`), `message` and `details`. */
export class SonaraAPIError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;

  constructor(status: number, code: string, message: string, details?: Record<string, unknown> | null) {
    super(`${status} ${code}: ${message}`);
    this.name = "SonaraAPIError";
    this.status = status;
    this.code = code;
    this.details = details ?? {};
  }

  /** Field errors of a `validation_error` (`{ name: ["required"] }`). */
  get fields(): Record<string, string[]> {
    const fields = this.details["fields"];
    return fields && typeof fields === "object" ? (fields as Record<string, string[]>) : {};
  }
}

export interface ClientOptions {
  apiKey: string;
  /** A custom fetch (tests, proxies). Defaults to the global fetch. */
  fetch?: typeof fetch;
  timeoutMs?: number;
  /** Retries for 429 and 503 answers (honoring `Retry-After`). */
  retries?: number;
  userAgent?: string;
}

export interface Page<T> {
  items: T[];
  next_cursor?: string | null;
}

export interface Track {
  id: string;
  title: string;
  artists: { id?: string; name: string }[];
  album?: { id: string; name: string } | null;
  duration_ms?: number | null;
  [key: string]: unknown;
}

export function apiRoot(baseUrl: string): string {
  const root = baseUrl.replace(/\/+$/, "");
  return root.endsWith("/api/v1") ? root : `${root}/api/v1`;
}

export function query(params?: Params): string {
  if (!params) return "";
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    if (Array.isArray(value)) value.forEach((item) => search.append(key, item));
    else search.append(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export class SonaraClient {
  readonly api: string;
  private readonly options: Required<Omit<ClientOptions, "userAgent">> & { userAgent?: string };

  constructor(baseUrl: string, options: ClientOptions) {
    this.api = apiRoot(baseUrl);
    this.options = {
      fetch: options.fetch ?? globalThis.fetch.bind(globalThis),
      timeoutMs: options.timeoutMs ?? 15_000,
      retries: options.retries ?? 2,
      apiKey: options.apiKey,
      userAgent: options.userAgent,
    };
  }

  /** Send a request; paths are relative to `/api/v1`. Returns the decoded JSON (or `null` for 204). */
  async request<T = unknown>(method: string, path: string, init: { params?: Params; body?: unknown } = {}): Promise<T> {
    const url = `${this.api}/${path.replace(/^\/+/, "")}${query(init.params)}`;
    const headers: Record<string, string> = { Authorization: `Bearer ${this.options.apiKey}`, Accept: "application/json" };
    if (init.body !== undefined) headers["Content-Type"] = "application/json";
    if (typeof window === "undefined") headers["User-Agent"] = this.options.userAgent ?? "sonara-sdk-js/1.0";
    let response: Response | undefined;
    for (let attempt = 0; attempt <= this.options.retries; attempt++) {
      response = await this.options.fetch(url, {
        method,
        headers,
        body: init.body === undefined ? undefined : JSON.stringify(init.body),
        signal: AbortSignal.timeout(this.options.timeoutMs),
      });
      if ((response.status === 429 || response.status === 503) && attempt < this.options.retries) {
        const wait = Number(response.headers.get("Retry-After") ?? "1");
        await sleep(Math.min(Number.isFinite(wait) ? wait : 1, 30) * 1000);
        continue;
      }
      break;
    }
    if (!response) throw new SonaraAPIError(0, "no_response", "no response");
    const text = await response.text();
    if (response.status >= 400) {
      let error: { code?: string; message?: string; details?: Record<string, unknown> } = {};
      try {
        error = (JSON.parse(text) as { error?: typeof error }).error ?? {};
      } catch {
        // not JSON
      }
      throw new SonaraAPIError(response.status, error.code ?? "http_error", error.message ?? text.slice(0, 200), error.details);
    }
    return (text ? JSON.parse(text) : null) as T;
  }

  get<T = unknown>(path: string, params?: Params): Promise<T> {
    return this.request<T>("GET", path, { params });
  }

  post<T = unknown>(path: string, body?: unknown): Promise<T> {
    return this.request<T>("POST", path, { body: body ?? {} });
  }

  put<T = unknown>(path: string, body?: unknown): Promise<T> {
    return this.request<T>("PUT", path, { body: body ?? {} });
  }

  patch<T = unknown>(path: string, body?: unknown): Promise<T> {
    return this.request<T>("PATCH", path, { body: body ?? {} });
  }

  delete<T = unknown>(path: string): Promise<T> {
    return this.request<T>("DELETE", path);
  }

  /** Every item of a cursor-paginated list (`{ items, next_cursor }`). */
  async *paginate<T = Record<string, unknown>>(path: string, params: Params = {}): AsyncGenerator<T> {
    let cursor: string | null | undefined;
    do {
      const page = await this.get<Page<T>>(path, { ...params, cursor });
      for (const item of page.items ?? []) yield item;
      cursor = page.next_cursor;
    } while (cursor);
  }

  // --- helpers for common endpoints ------------------------------------------------------------------------
  async tracks(ids?: string[], limit = 50): Promise<Track[]> {
    const page = await this.get<Page<Track>>("tracks", ids?.length ? { ids: ids.slice(0, 200) } : { limit });
    return page.items;
  }

  track(trackId: string): Promise<Track> {
    return this.get<Track>(`tracks/${encodeURIComponent(trackId)}`);
  }

  search(q: string, limit = 10): Promise<{ query: string; tracks: Track[]; albums: unknown[]; artists: unknown[] }> {
    return this.get("search", { q, limit });
  }

  nowPlaying(): Promise<Record<string, unknown>> {
    return this.get("me/now-playing");
  }

  recentlyPlayed(limit = 20): Promise<{ items: { played_at: string; track: Track }[] }> {
    return this.get("me/recently-played", { limit });
  }

  createPlaylist(name: string, trackIds: string[] = [], description = ""): Promise<Record<string, unknown> & { id: string }> {
    return this.post("playlists", { name, description, track_ids: trackIds });
  }

  addToPlaylist(playlistId: string, trackIds: string[]): Promise<Record<string, unknown>> {
    return this.post(`playlists/${encodeURIComponent(playlistId)}/tracks`, { track_ids: trackIds });
  }

  /** Start an import from a music link (needs the `imports:write` scope). */
  importLink(url: string, name?: string): Promise<Record<string, unknown>> {
    return this.post("integrations/import", { url, name: name ?? null });
  }
}

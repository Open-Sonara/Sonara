/**
 * Sonara Visualizer (Phase 44): what an overlay's page (`/overlay#viz_…`, for streaming software) asks the server, without an
 * account. The secret is behind `#`, so it never travels in an address; it goes in the header `X-Visualizer-Overlay` (the
 * gateway leaves it out of its log), with no cookies and no referrer. A secret that doesn't work any more is the same 404 as
 * one that never did. Not desktop-synced; no `next/*` imports.
 */
import type { OverlayLyrics, OverlayPage } from "../displays/types";

export const OVERLAY_HEADER = "X-Visualizer-Overlay";
export const OVERLAY_API = "/api/v1/public/visualizer/overlay";
const TOKEN = /^viz_[A-Za-z0-9_-]{16,96}$/;

export type Fetcher = (input: string, init: RequestInit) => Promise<Response>;

/** The address's fragment as a secret, or null. */
export function tokenFromHash(hash: string): string | null {
  const token = hash.replace(/^#/, "").trim();
  return TOKEN.test(token) ? token : null;
}

/** The overlay doesn't exist, was taken back, or is off: the page draws nothing and says so only to whoever looks. */
export class OverlayGone extends Error {
  constructor() {
    super("This overlay doesn’t exist, or it’s switched off.");
    this.name = "OverlayGone";
  }
}

const defaultFetch: Fetcher = (input, init) => fetch(input, init);

export function overlayFetch(token: string, path: string, signal?: AbortSignal, fetcher: Fetcher = defaultFetch): Promise<Response> {
  return fetcher(`${OVERLAY_API}${path}`, {
    headers: { [OVERLAY_HEADER]: token, Accept: "application/json" },
    credentials: "omit",
    cache: "no-store",
    referrerPolicy: "no-referrer",
    signal,
  });
}

/** What to draw and what plays now. */
export async function loadOverlayPage(token: string, signal?: AbortSignal, fetcher?: Fetcher): Promise<OverlayPage> {
  const response = await overlayFetch(token, "", signal, fetcher);
  if (response.status === 404 || response.status === 401) throw new OverlayGone();
  if (!response.ok) throw new Error(`overlay ${response.status}`);
  return (await response.json()) as OverlayPage;
}

/** The lyrics of what plays; null when there are none or they may not be shown. A track that just started may need a moment. */
export async function loadOverlayLyrics(token: string, key: string, signal?: AbortSignal, fetcher?: Fetcher): Promise<OverlayLyrics | null> {
  const response = await overlayFetch(token, `/lyrics?key=${encodeURIComponent(key)}`, signal, fetcher);
  if (!response.ok) return null;
  const answer = (await response.json()) as OverlayLyrics;
  return answer.key === key ? answer : null;
}

/** A picture (the cover, or one of the preset's) as a blob, or null. */
export async function loadOverlayBlob(token: string, path: string, signal?: AbortSignal, fetcher?: Fetcher): Promise<Blob | null> {
  try {
    const response = await overlayFetch(token, path, signal, fetcher);
    return response.ok ? await response.blob() : null;
  } catch {
    return null;
  }
}

/** The address of the cover of what plays. */
export const artworkPath = (key: string, size = 512) => `/artwork?key=${encodeURIComponent(key)}&size=${size}`;
/** The address of an image of the preset (`asset:<id>` or the id). */
export function imagePath(id: string): string | null {
  const uuid = /^(?:asset:)?([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/.exec(id)?.[1];
  return uuid ? `/images/${uuid}` : null;
}

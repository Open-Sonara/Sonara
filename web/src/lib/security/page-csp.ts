import { contentSecurityPolicy, isMediaSource, mediaSources } from "@/lib/security/csp";

/** The API's session cookie (server/sonara/api/deps.py). */
export const SESSION_COOKIE = "sonara_session";

/** Where the web server reaches the API: SONARA_API_URL, else the compose service. */
export function apiBaseUrl(env: Record<string, string | undefined>): string {
  return (env.SONARA_API_URL || "http://api:8000").replace(/\/+$/, "");
}

/**
 * Whether a request loads a page (a document or a frame) rather than data: client-side navigations, prefetches and
 * server actions don't need a policy of their own, so they don't cost a call to the API.
 */
export function isPageRequest(headers: Headers): boolean {
  if (headers.has("rsc") || headers.has("next-router-prefetch") || headers.get("purpose") === "prefetch" || headers.has("next-action")) return false;
  const dest = headers.get("sec-fetch-dest");
  if (dest) return dest === "document" || dest === "iframe";
  return (headers.get("accept") ?? "").includes("text/html");
}

/**
 * The storage origins the player streams from directly (`GET /api/v1/storage/media-origins`, asked with the visitor's
 * session, so only signed-in people learn them). Any failure (signed out, API unreachable, slow) gives none: the
 * player then falls back to streaming through Sonara.
 */
export async function storageMediaOrigins(
  session: string,
  { apiUrl, timeoutMs = 1500, fetchImpl = fetch }: { apiUrl: string; timeoutMs?: number; fetchImpl?: typeof fetch },
): Promise<string[]> {
  if (!/^[A-Za-z0-9_-]{16,512}$/.test(session)) return [];
  try {
    const response = await fetchImpl(`${apiUrl}/api/v1/storage/media-origins`, {
      headers: { cookie: `${SESSION_COOKIE}=${session}`, accept: "application/json" },
      signal: AbortSignal.timeout(timeoutMs),
      cache: "no-store",
      redirect: "error",
    });
    if (!response.ok) return [];
    const body = (await response.json()) as { origins?: unknown };
    return Array.isArray(body.origins) ? body.origins.filter((o): o is string => typeof o === "string" && isMediaSource(o)) : [];
  } catch {
    return [];
  }
}

/**
 * The Content Security Policy for a page request, or null when the request doesn't load a page. `media-src` gets the
 * addresses in SONARA_CSP_MEDIA_ORIGINS (optional) and, for signed-in visitors, those of the storage locations set to
 * direct or automatic streaming.
 */
export async function pagePolicy({
  headers,
  session,
  env,
  fetchImpl,
}: {
  headers: Headers;
  session: string | undefined;
  env: Record<string, string | undefined>;
  fetchImpl?: typeof fetch;
}): Promise<string | null> {
  if (!isPageRequest(headers)) return null;
  const fromStorage = session ? await storageMediaOrigins(session, { apiUrl: apiBaseUrl(env), fetchImpl }) : [];
  return contentSecurityPolicy([...mediaSources(env.SONARA_CSP_MEDIA_ORIGINS), ...fromStorage]);
}

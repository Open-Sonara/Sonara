export const CSRF_COOKIE = "sonara_csrf";
export const CSRF_HEADER = "X-CSRF-Token";

let memoryToken: string | null = null;

/** Stores the token returned by login / register / setup-admin / refresh / me. */
export function setCsrfToken(token: string | null): void {
  memoryToken = token && token.length > 0 ? token : null;
}

export function clearCsrfToken(): void {
  memoryToken = null;
}

export function readCsrfCookie(cookieString?: string): string | null {
  const source = cookieString ?? (typeof document === "undefined" ? "" : document.cookie);
  if (!source) return null;
  for (const part of source.split(";")) {
    const [rawName, ...rest] = part.trim().split("=");
    if (rawName === CSRF_COOKIE) {
      const value = rest.join("=");
      try {
        return decodeURIComponent(value) || null;
      } catch {
        return value || null;
      }
    }
  }
  return null;
}

/** In-memory token first, then the readable `sonara_csrf` cookie. */
export function getCsrfToken(): string | null {
  return memoryToken ?? readCsrfCookie();
}

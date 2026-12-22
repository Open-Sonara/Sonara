/**
 * Sonara Visualizer (Phase 44): the overlay page's secret. It's read from the address's fragment once and taken out of the
 * address bar and the history at once (`history.replaceState`), so it can't be read off a shared screen or the history. The
 * tab keeps it in `sessionStorage`: streaming software reloads the page it shows (OBS's "Refresh", "Refresh browser when
 * scene becomes active") with the address as it is now, and the overlay has to go on then. It's never in an address the
 * page asks for: it goes in a header and in the socket's hello.
 * Not desktop-synced; no `next/*` imports.
 */
import { useSyncExternalStore } from "react";
import { tokenFromHash } from "./public-api";

export const TOKEN_KEY = "sonara.visualizer.overlay.token";

type Store = Pick<Storage, "getItem" | "setItem">;
type Place = Pick<Location, "hash" | "pathname" | "search">;
type History = Pick<globalThis.History, "replaceState" | "state">;

let token: string | null = null;
let read = false;
const listeners = new Set<() => void>();

function session(): Store | null {
  try {
    return typeof sessionStorage === "undefined" ? null : sessionStorage;
  } catch {
    return null;
  }
}

/** The secret in the fragment (kept, and taken out of the address), else the one this tab kept. */
export function takeToken(place: Place = window.location, history: History = window.history, store: Store | null = session(), later: (fn: () => void) => void = (fn) => void setTimeout(fn, 0)): string | null {
  const found = tokenFromHash(place.hash);
  if (found) {
    try {
      store?.setItem(TOKEN_KEY, found);
    } catch {
      // a reload then needs the address again
    }
    const clean = place.pathname + place.search;
    history.replaceState(history.state, "", clean);
    // Next's router remembers the address the page was opened with and may write it back once it listens.
    later(() => history.replaceState(null, "", clean));
    return found;
  }
  if (place.hash) return null; // another fragment: not this overlay's
  try {
    return tokenFromHash(store?.getItem(TOKEN_KEY) ?? "");
  } catch {
    return null;
  }
}

function onHash(): void {
  const next = takeToken();
  if (next === null || next === token) return;
  token = next;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  if (!read) {
    read = true;
    token = takeToken();
  }
  if (listeners.size === 0) window.addEventListener("hashchange", onHash);
  listeners.add(listener);
  listener();
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) window.removeEventListener("hashchange", onHash);
  };
}

/** The secret; undefined until the page runs in the browser, null without one. */
export function useOverlayToken(): string | null | undefined {
  return useSyncExternalStore(
    subscribe,
    () => (read ? token : undefined),
    () => undefined,
  );
}

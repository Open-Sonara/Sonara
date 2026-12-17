/**
 * Sonara Blend (Phase 42), guests (BQ): what the guest page remembers in this browser, and how it takes a link out of the
 * address.
 *
 * A guest link is `/blend-guest#<token>`. Browsers don't send the part behind `#`, but it would stay in the address bar
 * and the history, so it's taken out at once and kept for this tab only, until it was used. The guest's own token is kept
 * for this tab (`sessionStorage`), or on this device (`localStorage`) when they ask for it.
 * Not desktop-synced; no `next/*` imports.
 */
import { useSyncExternalStore } from "react";
import type { ISODateTime } from "@/lib/api/types";

export interface GuestSession {
  /** Which Blend (the server's `blend.ref`). */
  ref: string;
  name: string;
  token: string;
  until: ISODateTime;
  /** The end of the link they joined with: opening it again leads back here. Too little of it to use it. */
  mark: string;
  /** Kept on this device, not only in this tab. */
  kept: boolean;
}

export interface GuestState {
  link: string | null;
  sessions: readonly GuestSession[];
}

const SESSIONS = "sonara.blend-guest";
const LINK = "sonara.blend-guest.link";
const MARK = 8;

type Area = "localStorage" | "sessionStorage";

// What couldn't be stored (blocked site data, no room), for as long as the page is open.
const memory: Record<Area, Map<string, string>> = { localStorage: new Map(), sessionStorage: new Map() };

function read(area: Area, key: string): string | null {
  const unstored = memory[area].get(key);
  if (unstored !== undefined) return unstored; // newer than what is stored
  try {
    return window[area].getItem(key);
  } catch {
    return null;
  }
}

function write(area: Area, key: string, value: string | null) {
  memory[area].delete(key);
  try {
    if (value === null) window[area].removeItem(key);
    else window[area].setItem(key, value);
  } catch {
    if (value !== null) memory[area].set(key, value);
  }
}

function readSessions(area: Area): GuestSession[] {
  try {
    const rows = JSON.parse(read(area, SESSIONS) ?? "[]") as unknown;
    if (!Array.isArray(rows)) return [];
    return rows.flatMap((row: Record<string, unknown> | null) =>
      row && ["ref", "name", "token", "until", "mark"].every((k) => typeof row[k] === "string")
        ? [{ ref: row.ref, name: row.name, token: row.token, until: row.until, mark: row.mark, kept: area === "localStorage" } as GuestSession]
        : [],
    );
  } catch {
    return [];
  }
}

function writeSessions(area: Area, sessions: GuestSession[]) {
  write(area, SESSIONS, sessions.length ? JSON.stringify(sessions.map(({ ref, name, token, until, mark }) => ({ ref, name, token, until, mark }))) : null);
}

let state: GuestState | null = null;
const listeners = new Set<() => void>();

function refresh() {
  const own = readSessions("sessionStorage");
  const refs = new Set(own.map((s) => s.ref));
  state = { link: read("sessionStorage", LINK), sessions: [...own, ...readSessions("localStorage").filter((s) => !refs.has(s.ref))] };
  for (const listener of listeners) listener();
}

/** Takes a link's token out of the address, if one is there. */
function takeLink() {
  const token = window.location.hash.slice(1).trim().slice(0, 200);
  if (!token) return;
  write("sessionStorage", LINK, token);
  const clean = window.location.pathname + window.location.search;
  window.history.replaceState(window.history.state, "", clean);
  // Next's router remembers the address the page was opened with and may write it back. Once it listens to
  // `replaceState` (after the first effects), a change without its own marks tells it the new address.
  window.setTimeout(() => window.history.replaceState(null, "", clean), 0);
}

function onHash() {
  takeLink();
  refresh();
}

function subscribe(listener: () => void): () => void {
  if (listeners.size === 0) {
    takeLink();
    window.addEventListener("hashchange", onHash);
    window.addEventListener("storage", refresh);
  }
  listeners.add(listener);
  refresh();
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) {
      state = null; // whoever looks next reads it anew
      window.removeEventListener("hashchange", onHash);
      window.removeEventListener("storage", refresh);
    }
  };
}

/** The link that was opened and the Blends this browser is in as a guest (null until the page runs in the browser). */
export function useGuestState(): GuestState | null {
  return useSyncExternalStore(
    subscribe,
    () => state,
    () => null,
  );
}

export const markOf = (link: string): string => link.slice(-MARK);

export const guestSessions = {
  save(session: GuestSession) {
    for (const area of ["localStorage", "sessionStorage"] as const) {
      const others = readSessions(area).filter((s) => s.ref !== session.ref);
      writeSessions(area, (area === "localStorage") === session.kept ? [...others, session] : others);
    }
    refresh();
  },
  forget(ref: string) {
    for (const area of ["localStorage", "sessionStorage"] as const) writeSessions(area, readSessions(area).filter((s) => s.ref !== ref));
    refresh();
  },
  forgetLink() {
    write("sessionStorage", LINK, null);
    refresh();
  },
};

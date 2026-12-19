/**
 * Sonara Insights (Phase 43), W5: what the page `/shared#<token>` asks, and how it takes the token out of its address
 * (docs/API.md, "Links without an account" and "Without an account").
 *
 * On purpose not the app's shared client: no cookies, no CSRF token, no "you were signed out". Whoever has the token sees
 * what it opens, so it's kept in this module's memory only: not in storage, not in a query key, not in a log, and never in an
 * address that is sent. It goes in the header `X-Insights-Link`. Loading the page again therefore needs the link again.
 * Not desktop-synced; no `next/*` imports.
 */
import { useSyncExternalStore } from "react";
import { ApiError, apiErrorFromResponse, isApiError } from "@/lib/api/errors";
import { isBusy, retryBusy } from "./busy";
import type { SharedLinkPage } from "./types";

const ADDRESS = "/api/v1/public/insights/link";
const HEADER = "X-Insights-Link";
const LONGEST = 200;

export interface OpenedLink {
  /** Which link was opened on this page, counted from 1: for query keys, in place of the token. 0: none. */
  visit: number;
}

let token: string | null = null;
let opened: OpenedLink = { visit: 0 };
const listeners = new Set<() => void>();

/** Takes a link's token out of the address, if one is there. */
function take(): void {
  const found = window.location.hash.slice(1).trim().slice(0, LONGEST);
  if (!found) return;
  token = found;
  opened = { visit: opened.visit + 1 };
  const clean = window.location.pathname + window.location.search;
  window.history.replaceState(window.history.state, "", clean);
  // Next's router remembers the address the page was opened with and may write it back. Once it listens to `replaceState`
  // (after the first effects), a change without its own marks tells it the new address.
  window.setTimeout(() => window.history.replaceState(null, "", clean), 0);
}

function onHash(): void {
  take();
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  if (listeners.size === 0) {
    take();
    window.addEventListener("hashchange", onHash);
  }
  listeners.add(listener);
  listener();
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) window.removeEventListener("hashchange", onHash);
  };
}

/** The link this page was opened with; null until the page runs in the browser. */
export function useOpenedLink(): OpenedLink | null {
  return useSyncExternalStore(
    subscribe,
    () => (listeners.size === 0 ? null : opened),
    () => null,
  );
}

async function ask(path: string, signal?: AbortSignal): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(`${ADDRESS}${path}`, {
      headers: { [HEADER]: token ?? "" },
      signal,
      credentials: "omit",
      cache: "no-store",
      referrerPolicy: "no-referrer",
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError({ status: 0, code: "network_error", message: "Couldn’t reach the server. Check your connection and try again." });
  }
  if (response.ok) return response;
  throw apiErrorFromResponse(response.status, await response.json().catch(() => null), response.headers);
}

export const publicLink = {
  page: async (signal?: AbortSignal): Promise<SharedLinkPage> => (await (await ask("", signal)).json()) as SharedLinkPage,
  /** The card as a picture, the way it was designed. */
  card: async (image: "png" | "svg", signal?: AbortSignal): Promise<Blob> => (await ask(`/card.${image}`, signal)).blob(),
};

/** Why a link shows nothing. `ended` is every 404: the server never says which of the reasons it was, and neither does the page. */
export type LinkTrouble = "ended" | "busy" | "often" | "closed" | "offline" | "failed";

export function linkTrouble(error: unknown): LinkTrouble {
  if (!isApiError(error)) return "failed";
  if (error.status === 404) return "ended";
  if (error.status === 429) return "often";
  if (error.status === 503) return isBusy(error) ? "busy" : "closed";
  return error.status === 0 ? "offline" : "failed";
}

/** A page the server is still counting is asked for again in a moment; everything else is an answer, or one for a person. */
export function retryLink(failures: number, error: unknown): boolean {
  return isBusy(error) && retryBusy(failures, error);
}

/** For tests: forget the link. */
export function forgetLink(): void {
  token = null;
  opened = { visit: 0 };
}

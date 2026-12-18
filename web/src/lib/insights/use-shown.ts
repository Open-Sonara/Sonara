"use client";

/**
 * Sonara Insights (Phase 43): which lists of recommendations were on the screen (`POST /insights/offers/shown`). Without it
 * nobody could tell "not chosen" from "never seen". Put the ref on the list:
 *
 *     <section ref={useShown("mix", mix.id, mix)}>
 *
 * A list counts once half of it (or half a screen of a long one) was visible for a second. What was seen is sent together,
 * every two seconds at most, and not at all while "Remember recommendations and what came of them" or Insights is off.
 * Not desktop-synced; no `next/*` imports.
 */
import { useEffect, useState } from "react";
import { insightsApi } from "./api";
import { useInsightsPreferences } from "./use-insights";
import type { ShownList } from "./types";

export const LOOKED_AT_MS = 1000;
export const SEND_AFTER_MS = 2000;
const MOST = 100; // lists in one request, the server's limit
const AGAIN_AFTER_MS = 12 * 3_600_000;

const said = new Map<string, { made: unknown; at: number }>();
let waiting: ShownList[] = [];
let timer: number | undefined;

function send(keepalive = false): void {
  window.clearTimeout(timer);
  timer = undefined;
  while (waiting.length > 0) {
    // it's a detail of the statistics: a failed request is neither shown nor sent again
    insightsApi.shown(waiting.slice(0, MOST), { keepalive }).catch(() => undefined);
    waiting = waiting.slice(MOST);
  }
}

if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") send(true);
  });
}

function wasSaid(key: string, made: unknown): boolean {
  const before = said.get(key);
  return before !== undefined && before.made === made && Date.now() - before.at < AGAIN_AFTER_MS;
}

function say(list: ShownList, made: unknown): void {
  const key = `${list.surface} ${list.set}`;
  if (wasSaid(key, made)) return;
  said.set(key, { made, at: Date.now() });
  waiting.push(list);
  timer ??= window.setTimeout(send, SEND_AFTER_MS);
}

/** For tests. */
export function forgetShown(): void {
  window.clearTimeout(timer);
  timer = undefined;
  waiting = [];
  said.clear();
}

/**
 * A ref for the element of a list. `set`: its name as the server knows it (null: none, say nothing). `made`: changes when the
 * list has other music (the answer it came with, or when it was made), so it's told again.
 */
export function useShown(surface: ShownList["surface"], set: string | null, made: unknown = null): (element: Element | null) => void {
  const [element, setElement] = useState<Element | null>(null);
  const preferences = useInsightsPreferences(set !== null, 10 * 60_000).data;
  const on = Boolean(preferences?.available && preferences.enabled && preferences.record_outcomes);
  useEffect(() => {
    if (!on || !element || set === null || typeof IntersectionObserver === "undefined" || wasSaid(`${surface} ${set}`, made)) return;
    let looked: number | undefined;
    const observer = new IntersectionObserver(
      (entries) => {
        const last = entries[entries.length - 1];
        const screen = last.rootBounds?.height ?? window.innerHeight;
        const seen = last.isIntersecting && (last.intersectionRatio >= 0.5 || last.intersectionRect.height >= screen / 2);
        if (!seen) {
          window.clearTimeout(looked);
          looked = undefined;
        } else {
          looked ??= window.setTimeout(() => {
            if (document.visibilityState === "hidden") return;
            say({ surface, set }, made);
            observer.disconnect();
          }, LOOKED_AT_MS);
        }
      },
      { threshold: [0, 0.1, 0.2, 0.3, 0.4, 0.5] },
    );
    observer.observe(element);
    return () => {
      window.clearTimeout(looked);
      observer.disconnect();
    };
  }, [on, element, surface, set, made]);
  return setElement;
}

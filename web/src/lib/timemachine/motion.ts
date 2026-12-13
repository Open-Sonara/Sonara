/**
 * Sonara Time Machine (Phase 41), W1: whether to keep things still. Both the system setting
 * (`prefers-reduced-motion: reduce`) and Sonara's own theme setting (`html[data-motion]` "reduced" or "none") count,
 * so the Timeline's zoom and scrolling never animate for someone who asked for less movement.
 * Not desktop-synced; no `next/*` imports.
 */
import { useSyncExternalStore } from "react";

const QUERY = "(prefers-reduced-motion: reduce)";

/** Whether the system or Sonara's theme asks for less movement (false where there's no window). */
export function prefersReducedMotion(): boolean {
  if (typeof window === "undefined") return false;
  const theme = document.documentElement.dataset.motion;
  if (theme === "reduced" || theme === "none") return true;
  return Boolean(window.matchMedia?.(QUERY).matches);
}

function subscribe(onChange: () => void): () => void {
  if (typeof window === "undefined") return () => {};
  const media = window.matchMedia?.(QUERY);
  media?.addEventListener?.("change", onChange);
  const observer = typeof MutationObserver === "undefined" ? null : new MutationObserver(onChange);
  observer?.observe(document.documentElement, { attributes: true, attributeFilter: ["data-motion"] });
  return () => {
    media?.removeEventListener?.("change", onChange);
    observer?.disconnect();
  };
}

/** {@link prefersReducedMotion}, kept current. */
export function useReducedMotion(): boolean {
  return useSyncExternalStore(subscribe, prefersReducedMotion, () => false);
}

/** `scrollIntoView` options that only move smoothly when movement is welcome. */
export function scrollOptions(reduced: boolean, block: ScrollLogicalPosition = "nearest"): ScrollIntoViewOptions {
  return { behavior: reduced ? "auto" : "smooth", block, inline: "nearest" };
}

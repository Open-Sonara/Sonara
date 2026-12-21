/**
 * Phase 44: which video the page shows now, for the visualizer. A file video's <video> element can be copied into the
 * picture; an embedded player (YouTube, Vimeo, Dailymotion) can't and mustn't: the picture goes beside it, never over it.
 * Whoever shows a video says so here; nothing here plays, pauses, seeks, mutes or moves an element.
 * No React, no `next/*` (the desktop app can take it as it is).
 */

export type VideoService = "YouTube" | "Vimeo" | "Dailymotion";

export type VideoPicture =
  | { kind: "file"; element: HTMLVideoElement }
  | { kind: "embed"; service: VideoService; element: HTMLElement }
  | null;

let current: VideoPicture = null;
const listeners = new Set<(picture: VideoPicture) => void>();

/** The video on the page now, or null. */
export function videoPicture(): VideoPicture {
  return current;
}

/** A file video once its <video> has its address, an embed with its box, or null when it goes. */
export function setVideoPicture(next: VideoPicture): void {
  if (next === current || (next && current && next.kind === current.kind && next.element === current.element)) return;
  current = next;
  for (const listener of [...listeners]) listener(next);
}

/** Forgets `element` if it is still the one shown: a video that goes can't take away the one that came after it. */
export function releaseVideoPicture(element: HTMLElement): void {
  if (current?.element === element) setVideoPicture(null);
}

/** Called with every change; returns the function that stops it. */
export function onVideoPicture(listener: (picture: VideoPicture) => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** What the visualizer's stage gets as `media.video`: a file video's element; never an embed. */
export function stageVideo(picture: VideoPicture): HTMLVideoElement | null {
  return picture?.kind === "file" ? picture.element : null;
}

/** An embedded player is on the page: the picture has to go beside it (`besideVideo`). */
export function embedShown(picture: VideoPicture): boolean {
  return picture?.kind === "embed";
}

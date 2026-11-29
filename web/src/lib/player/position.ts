/**
 * The exact playback position, read from the media element when asked (the player store's `currentTime` follows
 * `timeupdate`, a few times a second: too coarse for marking when a word is sung). The audio engine registers the
 * reader; null when nothing plays locally.
 */
let reader: (() => number) | null = null;

export function setPositionReader(read: (() => number) | null): void {
  reader = read;
}

/** Seconds into the current track, or null without a local player. */
export function readPosition(): number | null {
  return reader ? reader() : null;
}

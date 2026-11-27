import { artworkUrl } from "@/lib/library/track-mapping";
import { artistNames, type Track } from "./types";

/** Thin, feature-detected wrappers around the Media Session API. */

export function supportsMediaSession(): boolean {
  return typeof navigator !== "undefined" && "mediaSession" in navigator && Boolean(navigator.mediaSession);
}

export function setMediaMetadata(track: Track | null): void {
  if (!supportsMediaSession()) return;
  if (!track) {
    navigator.mediaSession.metadata = null;
    return;
  }
  if (typeof MediaMetadata === "undefined") return;
  navigator.mediaSession.metadata = new MediaMetadata({
    title: track.title,
    artist: artistNames(track),
    album: track.album?.title ?? "",
    artwork: track.artwork_url
      ? ([256, 512] as const).map((size) => ({
          src: new URL(artworkUrl(track.artwork_url, size)!, window.location.origin).toString(),
          sizes: `${size}x${size}`,
          type: "image/webp",
        }))
      : [],
  });
}

export function setMediaPlaybackState(state: MediaSessionPlaybackState): void {
  if (!supportsMediaSession()) return;
  navigator.mediaSession.playbackState = state;
}

export function setMediaPositionState(duration: number, position: number, playbackRate = 1): void {
  if (!supportsMediaSession() || typeof navigator.mediaSession.setPositionState !== "function") return;
  if (!Number.isFinite(duration) || duration <= 0) return;
  try {
    navigator.mediaSession.setPositionState({
      duration,
      position: Math.min(Math.max(position, 0), duration),
      playbackRate,
    });
  } catch {
    // Some browsers throw for transient invalid states; position is advisory.
  }
}

export type MediaSessionHandlers = Partial<Record<MediaSessionAction, MediaSessionActionHandler>>;

/** Registers action handlers and returns a cleanup function that unregisters them. */
export function registerMediaSessionHandlers(handlers: MediaSessionHandlers): () => void {
  if (!supportsMediaSession()) return () => {};
  const registered: MediaSessionAction[] = [];
  for (const [action, handler] of Object.entries(handlers) as [MediaSessionAction, MediaSessionActionHandler][]) {
    try {
      navigator.mediaSession.setActionHandler(action, handler);
      registered.push(action);
    } catch {
      // Action not supported by this browser.
    }
  }
  return () => {
    for (const action of registered) {
      try {
        navigator.mediaSession.setActionHandler(action, null);
      } catch {
        // ignore
      }
    }
  };
}

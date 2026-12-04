import { artworkUrl } from "@/lib/library/track-mapping";
import { webAudioStopsInBackground } from "./sound";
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

/** The lock screen's 10-second skips: on iPhone and iPad they take the place of previous and next track. */
const SKIP_ACTIONS: readonly MediaSessionAction[] = ["seekbackward", "seekforward"];

/**
 * Registers action handlers and returns a cleanup function that unregisters them.
 *
 * iPhone and iPad (`lockScreenTracks`): the lock screen, Control Center and the Dynamic Island show either previous and
 * next track or the 10-second skips, and they show the skips whenever the page handles `seekbackward` or
 * `seekforward`, so those two are left out there (dragging the scrubber still seeks, through `seekto`). iOS also
 * ignores handlers set before the page's audio becomes what's playing, so they're set again each time a media element
 * in the page starts playing.
 */
export function registerMediaSessionHandlers(
  handlers: MediaSessionHandlers,
  { lockScreenTracks = webAudioStopsInBackground() }: { lockScreenTracks?: boolean } = {},
): () => void {
  if (!supportsMediaSession()) return () => {};
  const registered = new Set<MediaSessionAction>();
  const set = (action: MediaSessionAction, handler: MediaSessionActionHandler | null) => {
    try {
      navigator.mediaSession.setActionHandler(action, handler);
      return true;
    } catch {
      // Action not supported by this browser.
      return false;
    }
  };
  const apply = () => {
    for (const [action, handler] of Object.entries(handlers) as [MediaSessionAction, MediaSessionActionHandler][]) {
      if (lockScreenTracks && SKIP_ACTIONS.includes(action)) continue;
      if (set(action, handler)) registered.add(action);
    }
    if (lockScreenTracks) for (const action of SKIP_ACTIONS) set(action, null);
  };
  apply();
  // Media events don't bubble, but a listener on the document sees them on the way down (the capture phase).
  if (lockScreenTracks && typeof document !== "undefined") document.addEventListener("playing", apply, true);
  return () => {
    if (lockScreenTracks && typeof document !== "undefined") document.removeEventListener("playing", apply, true);
    for (const action of registered) set(action, null);
  };
}

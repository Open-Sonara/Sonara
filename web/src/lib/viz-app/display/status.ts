/**
 * Sonara Visualizer (Phase 44): the line a display shows about what its picture rests on. "Live" only when the frames come
 * from the playing device's own analysis; the stored analysis and a picture that doesn't react say so (§59.28: synchronized
 * pictures are never passed off as live ones).
 * Not desktop-synced; no `next/*` imports.
 */
import type { ReceiverSnapshot } from "../live/display-link";
import { CLOSE } from "../live/protocol";

export type DisplayTone = "live" | "stored" | "still" | "waiting" | "trouble";

export interface DisplayStatus {
  tone: DisplayTone;
  title: string;
  detail: string | null;
  /** `connect`: it waits until somebody asks it to connect again. */
  action: "connect" | "sign_in" | "displays" | null;
}

/** What the picture's analysis says (the engine's hub). */
export interface PictureFacts {
  source: "live" | "remote" | "stored" | "demo" | null;
  basis: string;
  /** The hub's sentence why it isn't live, when there is one. */
  because: string | null;
}

const REASONS: Record<string, string> = {
  embed: "It plays an embedded video, whose sound can’t be analysed.",
  device: "It plays on another device.",
  elsewhere: "Its page isn’t sending what it hears.",
  ios: "On iPhone and iPad the sound can only be analysed with “Equalizer, crossfades and volume normalization” switched on in its Playback settings.",
  no_web_audio: "Its browser can’t analyse sound.",
  not_started: "Its analysis starts with the next song.",
  silent: "Only silence comes from it.",
  failed: "Its analysis stopped working.",
};

function seconds(at: number | null, now: number): string {
  if (at === null) return "in a moment";
  const s = Math.max(1, Math.round((at - now) / 1000));
  return `in ${s} s`;
}

export function displayStatus(snap: ReceiverSnapshot, picture: PictureFacts, now: number): DisplayStatus {
  const name = snap.session?.name || "your player";
  if (snap.link === "stopped") {
    switch (snap.code) {
      case CLOSE.CUT_OFF:
        return { tone: "trouble", title: "This display was cut off", detail: "It was ended on the Displays page. It stays dark until you connect it again.", action: "connect" };
      case CLOSE.UNAUTHENTICATED:
        return { tone: "trouble", title: "Signed out", detail: "Sign in on this screen again to show your music.", action: "sign_in" };
      case CLOSE.FORBIDDEN:
        return { tone: "trouble", title: "Not allowed", detail: "This account may not use displays any more.", action: null };
      case CLOSE.REPLACED:
        return { tone: "trouble", title: "Opened somewhere else", detail: "This display is open in another tab or window of this browser.", action: "connect" };
      case CLOSE.BAD_HELLO:
        return { tone: "trouble", title: "The server didn’t understand this display", detail: "Load the page again; Sonara may have been updated.", action: "connect" };
      default:
        return { tone: "trouble", title: "Not connected", detail: null, action: "connect" };
    }
  }
  if (snap.link === "waiting") {
    if (snap.code === CLOSE.OFF) return { tone: "trouble", title: "Displays are switched off", detail: `By the server or in your settings. It looks again ${seconds(snap.retryAt, now)}.`, action: "displays" };
    if (snap.code === CLOSE.TOO_MANY) return { tone: "trouble", title: "Too many displays", detail: `End one on the Displays page. It tries again ${seconds(snap.retryAt, now)}.`, action: "displays" };
    return { tone: "trouble", title: "Connection lost", detail: `Trying again ${seconds(snap.retryAt, now)}.`, action: null };
  }
  if (snap.link === "idle" || snap.link === "connecting") return { tone: "waiting", title: "Connecting…", detail: null, action: null };

  // Connected, through the server or in this browser.
  if (snap.error === "unknown_session" || (snap.following && snap.link === "socket" && !snap.session?.session))
    return { tone: "waiting", title: "The chosen player isn’t there", detail: "It isn’t one of your devices any more. Choose another one in this display’s settings.", action: null };
  if (!snap.session?.session) return { tone: "waiting", title: "Waiting for music", detail: snap.following ? "The chosen player isn’t on." : "Nothing plays on your devices.", action: null };
  if (!snap.state) return { tone: "waiting", title: "Waiting for music", detail: `${name} plays nothing it may show here.`, action: null };
  if (!snap.state.playing) return { tone: "waiting", title: `Paused on ${name}`, detail: null, action: null };

  if (picture.source === "remote" && picture.basis === "measured") return { tone: "live", title: `Live from ${name}`, detail: null, action: null };
  if ((picture.source === "remote" && picture.basis === "stored") || picture.source === "stored")
    return {
      tone: "stored",
      title: "Stored analysis",
      detail: snap.session.live ? `${name} follows the song’s stored analysis, so this picture does too.` : `${name} isn’t sending what it hears, so the picture follows the song’s stored analysis.`,
      action: null,
    };
  const why = (snap.state.reason && REASONS[snap.state.reason]) || picture.because;
  return { tone: "still", title: "Not reacting", detail: why ? `${name}: ${why}` : `Nothing about the sound of this song is known here, so the picture moves on its own.`, action: null };
}

/**
 * The Sonara desktop app's bridge (Open-Sonara/Sonara-Desktop). Version 0.1.0 of the app showed this web UI and added
 * `window.sonaraDesktop` to the connected server's pages; in a browser it is undefined and nothing here does anything.
 * The desktop player from 0.2.0 has its own copy of this module (the shared Connect code imports it).
 */

export type DesktopCommand = "toggle" | "next" | "previous";

/** What the app's tray menu and taskbar buttons show. */
export interface DesktopPlayback {
  available: boolean;
  playing: boolean;
  canPrevious: boolean;
  canNext: boolean;
  title: string | null;
  artist: string | null;
  /** The other device's name while this window works as its remote. */
  device: string | null;
}

export interface SonaraDesktopBridge {
  version: 1;
  platform: string;
  appVersion: string;
  deviceName: string;
  clientName: string;
  setPlayback(state: DesktopPlayback): void;
  onCommand(handler: (command: DesktopCommand) => void): () => void;
}

declare global {
  interface Window {
    sonaraDesktop?: unknown;
  }
}

/** The bridge when this page runs in the desktop app (version 1), otherwise null. */
export function desktopBridge(): SonaraDesktopBridge | null {
  if (typeof window === "undefined") return null;
  const bridge = window.sonaraDesktop as Partial<SonaraDesktopBridge> | null | undefined;
  if (!bridge || typeof bridge !== "object") return null;
  if (bridge.version !== 1 || typeof bridge.setPlayback !== "function" || typeof bridge.onCommand !== "function") return null;
  return bridge as SonaraDesktopBridge;
}

/** Whether this page runs in the Sonara desktop app. Safe anywhere on the client; false while rendering on the server. */
export function inDesktopApp(): boolean {
  return desktopBridge() !== null;
}

/**
 * How the interface names the device it runs on. In the desktop app it is "this computer" (where music plays) and
 * "this app" (what it can do), never "this browser".
 */
export function deviceWords(desktop: boolean) {
  return desktop
    ? { desktop: true, title: "This computer", where: "this computer", on: "on this computer", software: "this app", Software: "This app" }
    : { desktop: false, title: "This browser", where: "this browser", on: "in this browser", software: "this browser", Software: "This browser" };
}

export interface PlaybackInputs {
  /** The device that holds playback when it isn't this one (the player then works as its remote). */
  remoteName: string | null;
  remoteState: { track_id?: string | null; playing?: boolean } | null;
  local: { hasQueue: boolean; playing: boolean; canPrevious: boolean; canNext: boolean };
  track: { title: string; artist: string } | null;
}

/** The same rules as the player bar's buttons, so the tray and taskbar offer exactly what the player bar does. */
export function desktopPlayback({ remoteName, remoteState, local, track }: PlaybackInputs): DesktopPlayback {
  if (remoteName) {
    const available = Boolean(remoteState?.track_id);
    return {
      available,
      playing: available && Boolean(remoteState?.playing),
      canPrevious: available,
      canNext: available,
      title: available ? (track?.title ?? null) : null,
      artist: available ? track?.artist || null : null,
      device: remoteName,
    };
  }
  return {
    available: local.hasQueue,
    playing: local.hasQueue && local.playing,
    canPrevious: local.hasQueue && local.canPrevious,
    canNext: local.hasQueue && local.canNext,
    title: local.hasQueue ? (track?.title ?? null) : null,
    artist: local.hasQueue ? track?.artist || null : null,
    device: null,
  };
}

/**
 * The Sonara desktop app's bridge (Open-Sonara/Sonara-Desktop, docs/BRIDGE.md). The app adds `window.sonaraDesktop` to
 * the connected server's pages, and only there; in a browser it is undefined and nothing here does anything.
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

"use client";

import { useEffect, useState } from "react";
import { sendRemoteCommand, useDisplayedTrack, useRemoteState } from "@/components/connect/use-remote";
import { desktopBridge, desktopPlayback, type DesktopCommand, type SonaraDesktopBridge } from "@/lib/desktop/bridge";
import { artistNames } from "@/lib/player/types";
import { selectRemoteDevice, useConnectStore } from "@/stores/connect-store";
import { selectCanNext, selectCanPrevious, selectHasQueue, usePlayerStore } from "@/stores/player-store";

/** A command from the app's tray menu or taskbar buttons, handled like the player bar's buttons. */
function runCommand(command: DesktopCommand): void {
  if (selectRemoteDevice(useConnectStore.getState())) {
    sendRemoteCommand(command);
    return;
  }
  const player = usePlayerStore.getState();
  if (command === "toggle") player.togglePlay();
  else if (command === "next") player.next();
  else player.previous();
}

function DesktopReporter({ bridge }: { bridge: SonaraDesktopBridge }) {
  const { track, remote } = useDisplayedTrack();
  const remoteState = useRemoteState();
  const hasQueue = usePlayerStore(selectHasQueue);
  const playing = usePlayerStore((s) => s.isPlaying);
  const canPrevious = usePlayerStore(selectCanPrevious);
  const canNext = usePlayerStore(selectCanNext);

  const state = desktopPlayback({
    remoteName: remote?.name ?? null,
    remoteState,
    local: { hasQueue, playing, canPrevious, canNext },
    track: track ? { title: track.title, artist: artistNames(track) } : null,
  });
  const report = JSON.stringify(state);

  useEffect(() => {
    bridge.setPlayback(JSON.parse(report));
  }, [bridge, report]);

  useEffect(() => bridge.onCommand(runCommand), [bridge]);

  return null;
}

/**
 * In the Sonara desktop app: tells the app what's playing (for its tray menu and taskbar buttons) and takes its
 * play/pause, next and previous. Renders nothing, and does nothing in a browser.
 */
export function DesktopIntegration() {
  // Neither branch renders any markup, so the server (no window) and the browser can disagree without a mismatch.
  const [bridge] = useState(desktopBridge);
  return bridge ? <DesktopReporter bridge={bridge} /> : null;
}

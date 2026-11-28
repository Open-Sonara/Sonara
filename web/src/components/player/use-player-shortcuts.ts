"use client";

import { useEffect } from "react";
import { sendRemoteCommand, toggleRemoteMute } from "@/components/connect/use-remote";
import { interpolatePosition } from "@/lib/connect/protocol";
import { resolveShortcut } from "@/lib/player/shortcuts";
import { selectRemoteState, useConnectStore } from "@/stores/connect-store";
import { usePlayerStore } from "@/stores/player-store";

/**
 * Global player keyboard shortcuts (Space, ←/→, Shift+←/→, M). Keys pass
 * through untouched when nothing is queued, so Space still scrolls the page.
 * While another device holds playback (Sonara Connect) they control it.
 */
export function usePlayerShortcuts() {
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      const action = resolveShortcut(event);
      if (!action) return;
      const connect = useConnectStore.getState();
      const remote = selectRemoteState(connect);
      if (remote?.track_id) {
        event.preventDefault();
        switch (action.type) {
          case "mute":
            toggleRemoteMute();
            break;
          case "toggle":
            sendRemoteCommand("toggle");
            break;
          case "seek": {
            const position = interpolatePosition(remote, connect.stateAt, Date.now()) + action.delta * 1000;
            const max = remote.duration_ms ?? Number.POSITIVE_INFINITY;
            sendRemoteCommand("seek", Math.round(Math.min(Math.max(0, position), max)));
            break;
          }
          case "next":
            sendRemoteCommand("next");
            break;
          case "previous":
            sendRemoteCommand("previous");
            break;
        }
        return;
      }
      const player = usePlayerStore.getState();
      if (action.type === "mute") {
        event.preventDefault();
        player.toggleMute();
        return;
      }
      if (player.queue.length === 0) return;
      event.preventDefault();
      switch (action.type) {
        case "toggle":
          player.togglePlay();
          break;
        case "seek":
          player.seekBy(action.delta);
          break;
        case "next":
          player.next();
          break;
        case "previous":
          player.previous();
          break;
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);
}

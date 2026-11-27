"use client";

import { useEffect } from "react";
import { resolveShortcut } from "@/lib/player/shortcuts";
import { usePlayerStore } from "@/stores/player-store";

/**
 * Global player keyboard shortcuts (Space, ←/→, Shift+←/→, M). Keys pass
 * through untouched when nothing is queued, so Space still scrolls the page.
 */
export function usePlayerShortcuts() {
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      const action = resolveShortcut(event);
      if (!action) return;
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

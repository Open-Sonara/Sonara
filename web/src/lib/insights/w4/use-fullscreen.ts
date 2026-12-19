"use client";

/** Sonara Insights (Phase 43): fills the screen where the browser can, and the window where it can't (or it's refused). */
import { useCallback, useEffect, useState } from "react";

export function useFullscreen(): { on: boolean; toggle: () => void } {
  const [on, setOn] = useState(false);
  useEffect(() => {
    if (!on) return;
    // The whole document goes full screen, so menus and dialogs (which live in the body) still show.
    const left = () => !document.fullscreenElement && setOn(false);
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented && !document.fullscreenElement && !document.querySelector("[role=dialog],[role=menu]")) setOn(false);
    };
    document.addEventListener("fullscreenchange", left);
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("fullscreenchange", left);
      document.removeEventListener("keydown", key);
      if (document.fullscreenElement) void document.exitFullscreen().catch(() => undefined);
    };
  }, [on]);
  const toggle = useCallback(() => {
    if (!on) void Promise.resolve(document.documentElement.requestFullscreen?.()).catch(() => undefined);
    setOn(!on);
  }, [on]);
  return { on, toggle };
}

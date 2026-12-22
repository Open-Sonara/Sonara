"use client";

/**
 * Sonara Visualizer (Phase 44): the page streaming software shows (`/overlay#viz_…`). See-through; nothing but what the
 * overlay draws. Opened in a browser instead, an overlay that doesn't work says so in a line; inside OBS it stays empty, so
 * nothing about it ever lands in a stream.
 */
import { useState, useSyncExternalStore } from "react";
import type { OverlayView } from "@/lib/viz-app/overlay/runtime";
import { useOverlayToken } from "@/lib/viz-app/overlay/token";
import { OverlaySurface } from "./overlay-surface";

const noop = () => () => undefined;

export function OverlayPage() {
  const token = useOverlayToken();
  // OBS's browser source has `window.obsstudio`: nothing but the picture may show there.
  const inObs = useSyncExternalStore(
    noop,
    () => "obsstudio" in window,
    () => true,
  );
  const [phase, setPhase] = useState<OverlayView["phase"]>("loading");
  const said =
    token === null || phase === "gone" ? "This overlay doesn’t exist, or it’s switched off. Its owner finds a working address under Visualizer → Displays and overlays." : phase === "trouble" ? "The overlay can’t reach Sonara right now. It tries again by itself." : null;
  return (
    <main className="fixed inset-0 overflow-hidden bg-transparent" aria-label="Overlay">
      {/* See-through for streaming software: nothing of the app's own background. */}
      <style>{"html,body{background:transparent!important;color-scheme:normal!important}"}</style>
      <h1 className="sr-only">Sonara overlay</h1>
      {token && <OverlaySurface token={token} onView={(view) => setPhase(view.phase)} />}
      {said && !inObs && <p className="absolute top-4 left-4 max-w-md rounded-lg bg-black/75 px-4 py-3 text-sm text-white">{said}</p>}
    </main>
  );
}

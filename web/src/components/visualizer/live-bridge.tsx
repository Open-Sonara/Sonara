"use client";

import { useEffect } from "react";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { inDesktopApp } from "@/lib/desktop/bridge";
import { startPlayerLive } from "@/lib/viz-app/live/player";

/**
 * Sonara Visualizer (Phase 44): lets other screens, overlays and programs follow what this browser plays. Nothing is
 * connected or loaded until somebody does (`lib/viz-app/live/doorbell.ts`); the source needs `library.stream`.
 */
export function VisualizerLiveBridge() {
  const { user } = useAuth();
  const userId = user?.id;
  const canStream = hasPermission(user, "library.stream");

  useEffect(() => {
    if (!userId || !canStream) return;
    const live = startPlayerLive(userId, { client: inDesktopApp() ? "desktop" : "web" });
    return () => live.stop();
  }, [userId, canStream]);

  return null;
}

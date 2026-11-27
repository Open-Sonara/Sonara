"use client";

import { useEffect } from "react";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { QueueSyncController } from "@/lib/player/queue-sync-controller";

/** Runs server queue sync while a user who may stream is signed in. */
export function QueueSync() {
  const { user } = useAuth();
  const userId = user?.id ?? null;
  const canStream = hasPermission(user, "library.stream");
  useEffect(() => {
    if (!userId || !canStream) return;
    const controller = new QueueSyncController();
    void controller.start();
    return () => controller.stop();
  }, [userId, canStream]);
  return null;
}

"use client";

import { useSyncExternalStore } from "react";

const MINUTE = 60_000;

function subscribe(onChange: () => void): () => void {
  const timer = window.setInterval(onChange, MINUTE / 2);
  return () => window.clearInterval(timer);
}

const snapshot = () => Math.floor(Date.now() / MINUTE) * MINUTE;

/** The current time, to the minute (for previews such as the next cron runs). 0 while rendering on the server. */
export function useNowMinute(): number {
  return useSyncExternalStore(subscribe, snapshot, () => 0);
}

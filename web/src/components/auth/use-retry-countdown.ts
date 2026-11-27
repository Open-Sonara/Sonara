"use client";

import { useCallback, useEffect, useState } from "react";

/** A seconds countdown (e.g. from `Retry-After`). Returns [secondsLeft, start]. */
export function useRetryCountdown(): [number, (seconds: number) => void] {
  const [secondsLeft, setSecondsLeft] = useState(0);
  const active = secondsLeft > 0;
  useEffect(() => {
    if (!active) return;
    const id = window.setInterval(() => setSecondsLeft((s) => Math.max(0, s - 1)), 1000);
    return () => window.clearInterval(id);
  }, [active]);
  const start = useCallback((seconds: number) => setSecondsLeft(Math.max(0, Math.ceil(seconds))), []);
  return [secondsLeft, start];
}

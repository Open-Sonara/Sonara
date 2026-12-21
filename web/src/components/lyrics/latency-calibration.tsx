"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { measuredLatency } from "@/lib/lyrics/sync";

const CLICKS = 8;
const INTERVAL_S = 0.65;
const LEAD_S = 0.8;

type AudioContextClass = typeof AudioContext;

/**
 * Measures the delay between hearing a beat and pressing the key: reaction time plus the audio output's own delay
 * (large for Bluetooth headphones). Eight clicks play; tapping along with them gives the median gap, which the editor
 * takes off every mark. It can also be typed in.
 */
export function LatencyCalibration({
  markKey,
  onDone,
  uses = "Sonara takes the delay it measures off every mark.",
}: {
  markKey: string;
  onDone: (ms: number | null) => void;
  /** What the measured delay is used for, in a sentence. */
  uses?: string;
}) {
  const [state, setState] = useState<"idle" | "running" | "failed">("idle");
  const [manual, setManual] = useState("");
  const clicks = useRef<number[]>([]);
  const taps = useRef<number[]>([]);
  const ctxRef = useRef<AudioContext | null>(null);
  const timer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
      void ctxRef.current?.close();
    },
    [],
  );

  const tap = () => {
    if (state === "running") taps.current.push(performance.now());
  };

  useEffect(() => {
    if (state !== "running") return;
    const down = (e: KeyboardEvent) => {
      if (e.code !== markKey || e.repeat) return;
      e.preventDefault();
      e.stopPropagation();
      tap();
    };
    window.addEventListener("keydown", down, true);
    return () => window.removeEventListener("keydown", down, true);
  });

  const run = () => {
    const Ctx = (window.AudioContext ?? (window as unknown as { webkitAudioContext?: AudioContextClass }).webkitAudioContext) as AudioContextClass | undefined;
    if (!Ctx) {
      setState("failed");
      return;
    }
    const ctx = ctxRef.current ?? new Ctx();
    ctxRef.current = ctx;
    void ctx.resume();
    clicks.current = [];
    taps.current = [];
    const startAt = ctx.currentTime + LEAD_S;
    const offsetMs = performance.now() - ctx.currentTime * 1000;
    for (let i = 0; i < CLICKS; i++) {
      const at = startAt + i * INTERVAL_S;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = i % 4 === 0 ? 1320 : 990;
      gain.gain.setValueAtTime(0.0001, at);
      gain.gain.exponentialRampToValueAtTime(0.5, at + 0.005);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.06);
      osc.connect(gain).connect(ctx.destination);
      osc.start(at);
      osc.stop(at + 0.08);
      clicks.current.push(offsetMs + at * 1000);
    }
    setState("running");
    timer.current = window.setTimeout(() => {
      const ms = measuredLatency(clicks.current, taps.current);
      if (ms === null) setState("failed");
      else onDone(ms);
    }, (LEAD_S + CLICKS * INTERVAL_S + 0.8) * 1000);
  };

  return (
    <div className="grid gap-3" data-testid="latency-calibration">
      <p className="text-sm">
        Put on the headphones or speakers you’ll sync with. Eight clicks play: press the key ({markKey.replace(/^Key/, "")}) or the button with
        each one. {uses}
      </p>
      <Button size="lg" className="h-16 select-none touch-none" onPointerDown={(e) => (state === "running" ? (e.preventDefault(), tap()) : undefined)} onClick={state === "running" ? undefined : run}>
        {state === "running" ? "Tap with the clicks" : state === "failed" ? "Not enough taps: try again" : "Start the clicks"}
      </Button>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm text-muted-foreground">Or type it:</span>
        <Input type="number" min={0} max={600} step={10} value={manual} onChange={(e) => setManual(e.target.value)} className="w-24" aria-label="Delay in milliseconds" />
        <span className="text-sm text-muted-foreground">ms</span>
        <Button variant="outline" size="sm" disabled={manual === ""} onClick={() => onDone(Math.max(0, Math.min(600, Math.round(Number(manual) || 0))))}>
          Use
        </Button>
        <Button variant="ghost" size="sm" onClick={() => onDone(null)}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

"use client";

/**
 * Sonara Visualizer (Phase 44): ambient display. Slow and dim, for a screen in the background: an optional clock, what
 * plays, dimmer after a minute without anybody, everything moving a little every few minutes so nothing burns in, closing
 * after the device's time-out. It keeps the screen on only when this device's settings say so, and says why it can't
 * where it can't (VW24). A move, a touch or a key brings "Leave ambient".
 */
import { X } from "lucide-react";
import { Dialog as DialogPrimitive } from "radix-ui";
import { useCallback, useEffect, useRef, useState } from "react";
import { PlayerButton } from "@/components/player/player-controls";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { artistNames } from "@/lib/player/types";
import { cn } from "@/lib/utils";
import { wakeLockSupport } from "@/lib/viz-app/device";
import { ambientInsets } from "@/lib/viz-app/media";
import { closeViz, loadVizSession, useVizPlayer } from "@/lib/viz-app/player";
import { usePlayerStore } from "@/stores/player-store";
import { useVizDevice } from "./use-viz";
import { VizChip } from "./viz-chip";
import { useVizModule } from "./viz-module";
import { VizSurface } from "./viz-surface";

const DIM_AFTER_MS = 60_000;
const CONTROLS_MS = 3_000;
const SHIFT_EVERY_MS = 60_000;

/** The screen stays on while ambient is open, if the device's settings ask for it. The reason when it can't. */
function useWakeLock(wanted: boolean): string | null {
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    if (!wanted) return;
    const support = wakeLockSupport();
    if (!support.ok) {
      // Said once it's known; a browser without it stays without it.
      const timer = setTimeout(() => setProblem(support.reason || null), 0);
      return () => clearTimeout(timer);
    }
    let lock: WakeLockSentinel | null = null;
    let alive = true;
    const take = () => {
      if (document.visibilityState !== "visible" || lock) return;
      navigator.wakeLock.request("screen").then(
        (sentinel) => {
          if (!alive) return void sentinel.release().catch(() => undefined);
          lock = sentinel;
          sentinel.addEventListener("release", () => (lock = null));
          setProblem(null);
        },
        () => setProblem("The browser didn’t allow keeping the screen on (low battery, or a setting of the system)."),
      );
    };
    take();
    // The browser lets go when the tab is hidden; it's taken again when it's back.
    document.addEventListener("visibilitychange", take);
    return () => {
      alive = false;
      document.removeEventListener("visibilitychange", take);
      void lock?.release().catch(() => undefined);
    };
  }, [wanted]);
  return wanted ? problem : null;
}

function useNow(everyMs: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), everyMs);
    return () => clearInterval(timer);
  }, [everyMs]);
  return now;
}

export function VizAmbient() {
  const { settings: device } = useVizDevice();
  const { ambient } = device;
  const { track } = useDisplayedTrack();
  const playing = usePlayerStore((s) => s.isPlaying);
  const shown = useVizPlayer((s) => s.shown);
  const moduleViz = useVizModule();
  const stage = useVizPlayer((s) => s.stage);
  const now = useNow(ambient.clock ? 10_000 : SHIFT_EVERY_MS);
  const [awake, setAwake] = useState(true);
  const [dimmed, setDimmed] = useState(false);
  const lastInput = useRef(0);
  const controlsTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const wakeProblem = useWakeLock(device.keep_awake);

  const wake = useCallback(() => {
    lastInput.current = Date.now();
    setAwake(true);
    setDimmed(false);
    if (controlsTimer.current) clearTimeout(controlsTimer.current);
    controlsTimer.current = setTimeout(() => setAwake(false), CONTROLS_MS);
  }, []);
  useEffect(() => {
    lastInput.current = Date.now();
    controlsTimer.current = setTimeout(() => setAwake(false), CONTROLS_MS);
    return () => {
      if (controlsTimer.current) clearTimeout(controlsTimer.current);
    };
  }, []);

  // Dimmer after a minute without anybody; closed after the device's time-out (0: never).
  useEffect(() => {
    const timer = setInterval(() => {
      const idle = Date.now() - lastInput.current;
      if (idle >= DIM_AFTER_MS) setDimmed(true);
      if (ambient.timeout_min > 0 && idle >= ambient.timeout_min * 60_000) closeViz({ all: true });
    }, 5_000);
    return () => clearInterval(timer);
  }, [ambient.timeout_min]);
  useEffect(() => {
    void loadVizSession()
      .then(({ vizSession }) => vizSession().setDimmed(dimmed))
      .catch(() => undefined);
  }, [dimmed]);
  useEffect(
    () => () => {
      void loadVizSession()
        .then(({ vizSession }) => vizSession().setDimmed(false))
        .catch(() => undefined);
    },
    [],
  );

  const shift = ambient.shift ? ambientInsets(now) : undefined;
  const nudge = shift ? { transform: `translate(${((shift.left - shift.right) * 100).toFixed(2)}vw, ${((shift.top - shift.bottom) * 100).toFixed(2)}vh)` } : undefined;
  const time = new Date(now).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const text = dimmed ? "text-white/45" : "text-white/80";

  return (
    <DialogPrimitive.Root open onOpenChange={(open) => !open && closeViz()}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Content
          className={cn("dark fixed inset-0 z-50 overflow-hidden bg-black text-white outline-none", !awake && "cursor-none")}
          aria-describedby={undefined}
          data-viz-host
          data-testid="viz-ambient"
          data-dimmed={dimmed || undefined}
          onPointerMove={wake}
          onPointerDown={wake}
          onKeyDown={wake}
          onFocus={wake}
          onOpenAutoFocus={(event) => {
            event.preventDefault();
            (event.currentTarget as HTMLElement | null)?.focus();
          }}
          tabIndex={-1}
        >
          <DialogPrimitive.Title className="sr-only">Visualizer, ambient</DialogPrimitive.Title>
          <VizSurface place="ambient" className="absolute inset-0" shift={shift} />
          <div className="pointer-events-none absolute inset-0 flex flex-col justify-end px-[max(4rem,env(safe-area-inset-left))] pt-16 pb-[max(4rem,env(safe-area-inset-bottom))] transition-transform duration-[3000ms] ease-in-out motion-reduce:transition-none min-[1920px]:p-16" style={nudge}>
            <div className={cn("grid gap-1 transition-colors duration-1000", text)}>
              {ambient.clock && (
                <p className="text-5xl font-light tabular-nums min-[1920px]:text-8xl" data-testid="viz-ambient-clock">
                  <time dateTime={new Date(now).toISOString()}>{time}</time>
                </p>
              )}
              {track ? (
                <p className="max-w-[70vw] truncate text-lg min-[1920px]:text-3xl">
                  {track.title} <span className="opacity-75">· {artistNames(track)}</span>
                  {!playing && <span className="opacity-75"> · paused</span>}
                </p>
              ) : (
                <p className="text-lg min-[1920px]:text-3xl">Nothing plays</p>
              )}
            </div>
          </div>
          <div
            className={cn(
              "absolute inset-x-0 top-0 flex items-start justify-between gap-3 bg-gradient-to-b from-black/60 to-transparent px-[max(1rem,env(safe-area-inset-left))] pt-[max(1rem,env(safe-area-inset-top))] pr-[max(1rem,env(safe-area-inset-right))] pb-8 transition-opacity duration-300 motion-reduce:transition-none",
              awake ? "opacity-100" : "pointer-events-none opacity-0 focus-within:pointer-events-auto focus-within:opacity-100",
            )}
            data-testid="viz-ambient-controls"
          >
            <div className="flex min-w-0 items-center gap-2">
              <PlayerButton label="Leave ambient" onClick={() => closeViz()} size="md" className="rounded-full bg-black/45 text-white hover:bg-black/65 hover:text-white" testId="viz-ambient-close">
                <X className="size-5" aria-hidden />
              </PlayerButton>
              <span className="truncate text-sm text-white/85">{moduleViz ? `Ambient · ${moduleViz.title}` : stage?.state === "stopped" ? "Ambient · a lighter picture" : shown ? `Ambient · ${shown.name}` : "Ambient"}</span>
            </div>
            <div className="grid justify-items-end gap-2">
              <VizChip dark />
              {wakeProblem && (
                <p className="max-w-xs rounded-md bg-black/60 px-3 py-2 text-right text-xs text-white/85" data-testid="viz-wake-problem">
                  The screen may turn off: {wakeProblem}
                </p>
              )}
            </div>
          </div>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

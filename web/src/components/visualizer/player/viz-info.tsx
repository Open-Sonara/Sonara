"use client";

/**
 * Sonara Visualizer (Phase 44): "About this picture": the preset and why it shows, what the picture rests on, how it's
 * drawn right now, and the keys. In the view's menu and immersive's info panel.
 */
import Link from "next/link";
import { useEffect, useState } from "react";
import { cn } from "@/lib/utils";
import { chipText } from "@/lib/viz-app/chip";
import { VIZ_SETTINGS, vizBuilt } from "@/lib/viz-app/nav";
import { loadVizSession, useVizPlayer, vizSessionLoaded } from "@/lib/viz-app/player";

export interface VizStats {
  fps: number;
  frameMs: number;
  gpuMs: number | null;
  backend: "webgl2" | "canvas2d" | "lite" | null;
  width: number;
  height: number;
  scale: number;
  reduced: boolean;
}

/** The picture's numbers, once a second while `active`. */
export function useVizStats(active: boolean): VizStats | null {
  const [stats, setStats] = useState<VizStats | null>(null);
  useEffect(() => {
    if (!active || !vizSessionLoaded()) return;
    let alive = true;
    const read = () =>
      void loadVizSession()
        .then(({ vizSession }) => {
          if (alive) setStats(vizSession().stats());
        })
        .catch(() => undefined);
    read();
    const timer = setInterval(read, 1_000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [active]);
  return active ? stats : null;
}

export const BACKEND_NAMES: Record<string, string> = { webgl2: "WebGL 2", canvas2d: "Canvas", lite: "Lighter picture (no canvas)" };

/** The keys of the picture (decisions §13). V works everywhere in the app unless a field or a dialog has the focus. */
export const VIZ_KEYS: readonly { keys: string; does: string; where?: "immersive" }[] = [
  { keys: "V", does: "Open or close the visualizer" },
  { keys: "F", does: "Full screen on or off", where: "immersive" },
  { keys: "N / P", does: "Next or previous preset" },
  { keys: "L", does: "Lyrics on or off" },
  { keys: "I", does: "This information", where: "immersive" },
  { keys: "↑ / ↓", does: "Stronger or calmer", where: "immersive" },
  { keys: "Space", does: "Play or pause" },
  { keys: "← / →", does: "Back or forward 5 seconds" },
  { keys: "Esc", does: "Leave full screen, then close" },
];

export function VizKeys({ dark = false }: { dark?: boolean }) {
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-sm">
      {VIZ_KEYS.map((k) => (
        <div key={k.keys} className="contents">
          <dt>
            <kbd className={cn("rounded border px-1.5 py-px font-mono text-xs", dark ? "border-white/30 bg-white/10" : "border-border bg-muted")}>{k.keys}</kbd>
          </dt>
          <dd className={dark ? "text-white/85" : "text-muted-foreground"}>
            {k.does}
            {k.where === "immersive" && <span className="sr-only"> (immersive)</span>}
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function VizInfo({ dark = false, keys = true, active = true }: { dark?: boolean; keys?: boolean; active?: boolean }) {
  const shown = useVizPlayer((s) => s.shown);
  const why = useVizPlayer((s) => s.why);
  const basis = useVizPlayer((s) => s.basis);
  const stage = useVizPlayer((s) => s.stage);
  const stats = useVizStats(active);
  const chip = chipText(basis, stage);
  const muted = dark ? "text-white/80" : "text-muted-foreground";
  const heading = cn("text-xs font-semibold uppercase tracking-[0.08em]", muted);
  return (
    <div className="grid gap-4 text-sm" data-testid="viz-info">
      <section className="grid gap-1" aria-label="Preset">
        <h3 className={heading}>Preset</h3>
        <p className="font-medium">{stage?.state === "stopped" ? "A lighter picture" : (shown?.name ?? "Starting…")}</p>
        {shown && stage?.state !== "stopped" && shown.author && <p className={muted}>By {shown.author}</p>}
        {why && (
          <p className={muted}>
            <span className="font-medium">Why this preset? </span>
            {why}
          </p>
        )}
      </section>
      <section className="grid gap-1" aria-label="What it rests on">
        <h3 className={heading}>What it follows</h3>
        <p className="font-medium">{chip.label}</p>
        <p className={muted}>{chip.detail}</p>
      </section>
      {stats && (
        <section className="grid gap-1" aria-label="Drawing">
          <h3 className={heading}>Drawing</h3>
          <p className={muted}>
            {BACKEND_NAMES[stats.backend ?? ""] ?? "Not drawing"} · {Math.round(stats.fps)} frames a second · {stats.frameMs.toFixed(1)} ms a frame · {stats.width} × {stats.height} px
            {stats.reduced && " · resolution lowered to keep it smooth"}
          </p>
        </section>
      )}
      {keys && (
        <section className="grid gap-2" aria-label="Keys">
          <h3 className={heading}>Keys</h3>
          <VizKeys dark={dark} />
        </section>
      )}
      {vizBuilt("settings") && (
        <Link href={VIZ_SETTINGS} className={cn("justify-self-start rounded-sm underline-offset-4 outline-none hover:underline focus-visible:ring-2", dark ? "text-white focus-visible:ring-white" : "text-brand-text focus-visible:ring-ring")}>
          Visualizer settings
        </Link>
      )}
    </div>
  );
}

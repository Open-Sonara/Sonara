"use client";

/**
 * Sonara Visualizer (Phase 44): "About this picture": the preset and why it shows, the song's timeline (and the ones to
 * pick for this time), what the picture rests on, how it's drawn right now, and the keys. In the view's menu and
 * immersive's info panel.
 */
import Link from "next/link";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/lib/auth/auth-provider";
import { cn } from "@/lib/utils";
import { chipText } from "@/lib/viz-app/chip";
import { VIZ_SETTINGS, vizBuilt } from "@/lib/viz-app/nav";
import { chooseVizTimeline, hearsText, leaveVizForPage, loadVizSession, useVizPlayer, vizSessionLoaded } from "@/lib/viz-app/player";
import { canMakeTimelines, newTimelineHref } from "@/lib/viz-app/timelines/links";
import { useVizModule } from "./viz-module";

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
  const moduleViz = useVizModule();
  // While a module draws, the stage rests: its numbers and what it follows aren't the picture's.
  const stats = useVizStats(active && !moduleViz);
  const chip = chipText(basis, stage);
  const muted = dark ? "text-white/80" : "text-muted-foreground";
  const heading = cn("text-xs font-semibold uppercase tracking-[0.08em]", muted);
  return (
    <div className="grid gap-4 text-sm" data-testid="viz-info">
      {moduleViz ? (
        <section className="grid gap-1" aria-label="Module visualizer" data-testid="viz-info-module">
          <h3 className={heading}>Module visualizer</h3>
          <p className="font-medium">{moduleViz.title}</p>
          <p className={muted}>By the module {moduleViz.moduleName}</p>
          <p className={muted}>{hearsText(moduleViz.hears)}</p>
          {why && (
            <p className={muted}>
              <span className="font-medium">Why this picture? </span>
              {why} It stays until you choose a preset or a timeline.
            </p>
          )}
        </section>
      ) : (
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
      )}
      <VizTimelines dark={dark} />
      {!moduleViz && (
        <section className="grid gap-1" aria-label="What it rests on">
          <h3 className={heading}>What it follows</h3>
          <p className="font-medium">{chip.label}</p>
          <p className={muted}>{chip.detail}</p>
        </section>
      )}
      {stats && !moduleViz && (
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
        <Link href={VIZ_SETTINGS} onClick={leaveVizForPage} className={linkClass(dark)}>
          Visualizer settings
        </Link>
      )}
    </div>
  );
}

const linkClass = (dark: boolean) =>
  cn("justify-self-start rounded-sm underline-offset-4 outline-none hover:underline focus-visible:ring-2", dark ? "text-white focus-visible:ring-white" : "text-brand-text focus-visible:ring-ring");

/**
 * The song's visualizer timeline: the one that plays (the person's own plays by itself), "Not this time", the others to
 * play this time (shared ones play only like this), and the song's timelines page.
 */
function VizTimelines({ dark }: { dark: boolean }) {
  const info = useVizPlayer((s) => s.timeline);
  const { user } = useAuth();
  const [busy, setBusy] = useState(false);
  const make = canMakeTimelines(user);
  if (!vizBuilt("timelines") || !info || (!info.playing && !info.offered.length && !make)) return null;
  const { playing, offered } = info;
  const muted = dark ? "text-white/80" : "text-muted-foreground";
  const pick = async (id: string | null) => {
    setBusy(true);
    try {
      await chooseVizTimeline(id);
    } finally {
      setBusy(false);
    }
  };
  const whose = (t: { mine: boolean; sharedBy: string | null }) => (t.mine ? "Yours" : t.sharedBy ? `Shared by ${t.sharedBy}` : "Shared with you");
  return (
    <section className="grid gap-1.5" aria-label="Timeline" data-testid="viz-timeline">
      <h3 className={cn("text-xs font-semibold uppercase tracking-[0.08em]", muted)}>Timeline</h3>
      {playing ? (
        <>
          <p className="font-medium">{playing.name}</p>
          <p className={muted}>
            {playing.chosen ? `${playing.mine ? "Yours" : whose(playing)}, picked for this time.` : "Yours: it plays with this song by itself."}
          </p>
          <Button size="sm" variant={dark ? "secondary" : "outline"} className="justify-self-start" disabled={busy} onClick={() => void pick(null)}>
            Not this time
          </Button>
        </>
      ) : (
        (offered.length > 0 || make) && <p className={muted}>No timeline plays with this song now.</p>
      )}
      {offered.length > 0 && (
        <ul className="grid gap-1" aria-label={playing ? "Other timelines for this song" : "Timelines for this song"}>
          {offered.slice(0, 5).map((t) => (
            <li key={t.id} className="flex min-w-0 flex-wrap items-center gap-x-2">
              <Button size="sm" variant="ghost" className={cn("h-auto min-h-8 max-w-full justify-start px-2 text-left whitespace-normal", dark && "text-white hover:bg-white/10 hover:text-white")} disabled={busy} onClick={() => void pick(t.id)}>
                Play “{t.name}”
              </Button>
              <span className={cn("text-xs", muted)}>{whose(t)}</span>
            </li>
          ))}
        </ul>
      )}
      {make && (
        <Link href={newTimelineHref(info.trackId)} onClick={leaveVizForPage} className={linkClass(dark)} data-testid="viz-timeline-make">
          {playing || offered.length ? "Timelines for this song" : "Make a timeline for this song"}
        </Link>
      )}
    </section>
  );
}

"use client";

/**
 * Sonara Visualizer (Phase 44), U5: "Play as visuals" for a Rewind (also one artist's or genre's, and Time Machine's saved
 * ones): its cards one after the other on a plate over a moving picture, each giving the colors of the cover it is about.
 * The picture follows what plays and moves slowly when nothing does; no sound is started. The picture's code is loaded with
 * `import()` when the button is pressed, not before.
 */
import { ChevronLeft, ChevronRight, Pause, Play, RotateCcw, Sparkles, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { type CardReport, SlideContent } from "@/components/rewind/cards";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { useReducedMotion } from "@/lib/timemachine/motion";
import { cn } from "@/lib/utils";
import { canUseVisualizer, vizBuilt } from "@/lib/viz-app/nav";
import { useVisualizerOnForMe } from "@/lib/viz-app/on-for-me";
import { type RecapInput, recapScenes, recapSeconds, type RecapScene, sceneAt, sceneStart } from "@/lib/viz-app/rewind";
import type { RecapRun } from "@/lib/viz-app/rewind-visuals";
import { useVizSettings, vizIsOn } from "@/lib/viz-app/use-visualizer";

const TICK_MS = 250;

/** The button, for the row of a story's controls; nothing when the Visualizer isn't there for the person or there's nothing to show. */
export function PlayAsVisuals({ title, report, slides, cardReport }: RecapInput & { cardReport: CardReport }) {
  const user = useCurrentUser();
  const on = useVisualizerOnForMe();
  const [open, setOpen] = useState(false);
  const scenes = useMemo(() => recapScenes({ title, report, slides }), [title, report, slides]);
  if (!vizBuilt("player") || !canUseVisualizer(user) || !on || scenes.length === 0) return null;
  return (
    <>
      <Button variant="ghost" size="sm" onClick={() => setOpen(true)} data-testid="rewind-play-visuals">
        <Sparkles aria-hidden /> Play as visuals
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        {open && (
          <DialogContent
            showCloseButton={false}
            className="top-0 left-0 grid h-dvh w-screen max-w-none translate-x-0 translate-y-0 grid-rows-[minmax(0,1fr)_auto] gap-0 rounded-none bg-black p-0 text-white ring-0 sm:max-w-none"
            data-testid="rewind-visuals"
          >
            <Screen scenes={scenes} title={title} report={cardReport} onClose={() => setOpen(false)} />
          </DialogContent>
        )}
      </Dialog>
    </>
  );
}

function Screen({ scenes, title, report, onClose }: { scenes: RecapScene[]; title: string; report: CardReport; onClose: () => void }) {
  const stageRef = useRef<HTMLDivElement>(null);
  const run = useRef<RecapRun | null>(null);
  const reduced = useReducedMotion();
  const settings = useVizSettings();
  const [elapsed, setElapsed] = useState(0);
  const [playing, setPlaying] = useState(true);
  const [trouble, setTrouble] = useState(false);
  const total = recapSeconds(scenes);
  const at = sceneAt(scenes, elapsed) ?? { index: 0, progress: 0 };
  const scene = scenes[at.index];
  const finished = elapsed >= total;
  const answer = settings.data;
  const on = vizIsOn(answer);

  // The picture: once, when the settings are known (their safety holds here too).
  useEffect(() => {
    const container = stageRef.current;
    if (!container || on !== true || !answer) return;
    let cancelled = false;
    void import("@/lib/viz-app/rewind-visuals")
      .then(({ startRecap }) => startRecap(container, { preset: answer.settings.start_preset, safety: answer.settings.safety, reducedMotion: reduced }))
      .then(
        (started) => {
          if (cancelled) return started.stop();
          run.current = started;
          started.scene(scenes[0]);
        },
        () => !cancelled && setTrouble(true),
      );
    return () => {
      cancelled = true;
      run.current?.stop();
      run.current = null;
    };
    // `reduced` and the settings count when it opens; a change while it shows doesn't start it again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [on]);

  useEffect(() => {
    run.current?.scene(scene);
  }, [scene]);

  useEffect(() => {
    if (!playing || finished) return;
    const timer = window.setInterval(() => setElapsed((e) => Math.min(total, e + TICK_MS / 1000)), TICK_MS);
    return () => window.clearInterval(timer);
  }, [playing, finished, total]);

  const go = (index: number) => setElapsed(sceneStart(scenes, Math.max(0, Math.min(scenes.length - 1, index))));
  const toggle = () => {
    if (finished) {
      setElapsed(0);
      setPlaying(true);
    } else setPlaying((p) => !p);
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.target instanceof HTMLButtonElement && (event.key === " " || event.key === "Enter")) return;
    if (event.key === "ArrowRight") go(at.index + 1);
    else if (event.key === "ArrowLeft") go(at.index - 1);
    else if (event.key === " ") toggle();
    else return;
    event.preventDefault();
  };

  return (
    <div className="contents" onKeyDown={onKeyDown}>
      <DialogTitle className="sr-only">{title} as visuals</DialogTitle>
      <DialogDescription className="sr-only">Your Rewind’s cards one after the other over a picture that moves with what plays. Arrow keys go back and on, Space pauses, Escape closes.</DialogDescription>
      <div className="relative min-h-0 overflow-hidden">
        <div ref={stageRef} className="absolute inset-0" aria-hidden />
        <div className="absolute inset-0 grid place-items-center overflow-y-auto p-4 sm:p-8">
          <div
            key={scene.id}
            className={cn(
              "grid w-full max-w-xl gap-3 rounded-2xl bg-background/90 p-5 text-foreground shadow-2xl backdrop-blur-md sm:p-7",
              !reduced && "animate-in fade-in-0 duration-700",
            )}
            data-testid="rewind-visuals-card"
          >
            {scene.slide ? (
              <SlideContent slide={scene.slide} report={report} />
            ) : (
              <div className="grid gap-2 py-6 text-center">
                <p className="text-sm font-medium text-muted-foreground">Your Rewind</p>
                <p className="text-3xl font-semibold tracking-tight text-balance sm:text-4xl">{title}</p>
                {scene.line && <p className="text-muted-foreground">{scene.line}</p>}
              </div>
            )}
          </div>
        </div>
        {(trouble || on === false) && (
          <p className="absolute inset-x-4 top-4 mx-auto w-fit rounded-full bg-black/60 px-3 py-1.5 text-sm" role="status">
            {on === false ? "The visualizer is off, so the cards show without a picture." : "The picture couldn’t start here, so the cards show without it."}
          </p>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2 bg-black/80 px-3 py-2 sm:px-5">
        <Button variant="ghost" size="icon" className="text-white hover:bg-white/15 hover:text-white" onClick={() => go(at.index - 1)} disabled={at.index === 0} aria-label="Previous card">
          <ChevronLeft aria-hidden />
        </Button>
        <Button variant="ghost" size="icon" className="text-white hover:bg-white/15 hover:text-white" onClick={toggle} aria-label={finished ? "From the start" : playing ? "Pause" : "Play"} data-testid="rewind-visuals-toggle">
          {finished ? <RotateCcw aria-hidden /> : playing ? <Pause aria-hidden /> : <Play aria-hidden />}
        </Button>
        <Button variant="ghost" size="icon" className="text-white hover:bg-white/15 hover:text-white" onClick={() => go(at.index + 1)} disabled={at.index >= scenes.length - 1} aria-label="Next card">
          <ChevronRight aria-hidden />
        </Button>
        <div className="mx-2 h-1 min-w-24 flex-1 overflow-hidden rounded-full bg-white/20" role="progressbar" aria-label="How far it is" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round((elapsed / Math.max(1, total)) * 100)}>
          <div className="h-full bg-white" style={{ width: `${(elapsed / Math.max(1, total)) * 100}%` }} />
        </div>
        <span className="text-sm tabular-nums text-white/80" aria-hidden>
          {at.index + 1} / {scenes.length}
        </span>
        <Button variant="ghost" size="icon" className="text-white hover:bg-white/15 hover:text-white" onClick={onClose} aria-label="Close" data-testid="rewind-visuals-close">
          <X aria-hidden />
        </Button>
      </div>
      <p className="sr-only" aria-live="polite" aria-atomic="true">
        Card {at.index + 1} of {scenes.length}: {scene.title}
      </p>
    </div>
  );
}

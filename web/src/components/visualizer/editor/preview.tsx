"use client";

/**
 * Sonara Visualizer (Phase 44), editor: the live preview and what it says about the preset: what it reacts to (the song
 * that plays, or the sample signal, labelled as such), how much it flashes and moves and why, and what it costs: the
 * estimate from the catalog beside what this device measures.
 */
import { Pause, Play } from "lucide-react";
import { useEffect, useState, useSyncExternalStore, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Slider } from "@/components/ui/slider";
import { cn } from "@/lib/utils";
import type { HubStatus } from "@/lib/visualizer/analysis/hub";
import type { StageStats, StageStatus } from "@/lib/visualizer/render/stage";
import type { Transform } from "@/lib/visualizer/scene/types";
import { FLASHING_WORDS, loadWord, MOTION_WORDS, type FloorFacts, type Load } from "@/lib/viz-app/editor/facts";
import { TransformHandles } from "./transform-handles";
import { SAMPLE_MARKS, SAMPLE_SECONDS, type SampleClock } from "./use-stage";

export type Signal = "song" | "sample";

/** What the preview rests on, in a sentence. */
export function basisWords(signal: Signal, status: HubStatus | null): string {
  if (signal === "sample") return "Sample signal: made up by Sonara to try a preset, not your music.";
  if (!status) return "Listening…";
  if (status.basis === "none") return status.reason ?? "Nothing is playing. Play a song, or try the sample signal.";
  if (status.silent) return "It hears nothing at the moment.";
  if (status.basis === "stored") return "Reacts to the stored analysis of this song.";
  if (status.basis === "estimated") return "Reacts to an estimate of the sound.";
  if (status.basis === "simulated") return "Reacts to a simulated signal.";
  return "Reacts to what plays now.";
}

export function stateWords(status: StageStatus | null, failed: boolean): string | null {
  if (failed) return "The preview couldn't start in this browser.";
  if (!status) return "Starting the preview…";
  if (status.lite) return status.lite;
  if (status.state === "stopped") return status.reason ?? "The preview stopped.";
  return null;
}

function useSamplePosition(clock: SampleClock): { at: number; playing: boolean } {
  const [at, setAt] = useState(() => clock.position());
  const playing = useSyncExternalStore(
    (listener) => clock.onChange(listener),
    () => clock.playing(),
    () => true,
  );
  useEffect(() => {
    const timer = setInterval(() => setAt(clock.position()), 250);
    const stop = clock.onChange(() => setAt(clock.position()));
    return () => {
      clearInterval(timer);
      stop();
    };
  }, [clock]);
  return { at, playing };
}

function SampleControls({ clock }: { clock: SampleClock }) {
  const { at, playing } = useSamplePosition(clock);
  const now = [...SAMPLE_MARKS].reverse().find((m) => at >= m.at)?.label ?? SAMPLE_MARKS[0].label;
  return (
    <div className="grid gap-2" data-testid="viz-sample-controls">
      <div className="flex items-center gap-3">
        <Button type="button" variant="outline" size="icon" aria-label={playing ? "Pause the sample signal" : "Play the sample signal"} onClick={() => clock.setPlaying(!playing)}>
          {playing ? <Pause className="size-4" aria-hidden /> : <Play className="size-4" aria-hidden />}
        </Button>
        <Slider
          className="min-w-0 flex-1"
          min={0}
          max={SAMPLE_SECONDS}
          step={0.5}
          value={[at]}
          onValueChange={([v]) => clock.seek(v)}
          thumbProps={{ "aria-label": "Place in the sample signal", "aria-valuetext": `${Math.floor(at)} seconds, ${now}` }}
        />
        <span className="w-20 shrink-0 text-right text-xs tabular-nums text-muted-foreground">{now}</span>
      </div>
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Go to a part of the sample signal">
        {SAMPLE_MARKS.map((mark) => (
          <button
            key={mark.label}
            type="button"
            onClick={() => clock.seek(mark.at)}
            aria-pressed={now === mark.label}
            className={cn(
              "rounded-full border border-border px-2.5 py-0.5 text-xs outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring",
              now === mark.label && "border-brand bg-brand/10",
            )}
          >
            {mark.label}
          </button>
        ))}
      </div>
    </div>
  );
}

export interface PreviewProps {
  name: string;
  stageRef(element: HTMLDivElement | null): void;
  signal: Signal;
  onSignal(signal: Signal): void;
  sample: SampleClock;
  status: StageStatus | null;
  hubStatus: HubStatus | null;
  stats: StageStats | null;
  failed: boolean;
  facts: FloorFacts;
  load: Load;
  /** Imported code waits for "Run". */
  waiting: boolean;
  onRun(): void;
  /** The chosen layer, for the handles. */
  handles: { name: string; transform: Transform; onChange(next: Partial<Transform>): void } | null;
  /** Reduced motion is on for the preview. */
  reduced: boolean;
  compact?: boolean;
  /** One column: the picture stays at the top while what comes after it (`after`, the editor's parts) scrolls under it. */
  sticky?: boolean;
  after?: ReactNode;
}

export function Preview({ name, stageRef, signal, onSignal, sample, status, hubStatus, stats, failed, facts, load, waiting, onRun, handles, reduced, compact, sticky, after }: PreviewProps) {
  const problem = stateWords(status, failed);
  const declaredFlashing = facts.said.flashing;
  const declaredMotion = facts.said.motion;
  const factList = (
    <dl className="grid gap-x-4 gap-y-2 text-sm sm:grid-cols-2" data-testid="viz-edit-facts">
      <div>
        <dt className="text-xs text-muted-foreground">Flashing</dt>
        <dd>
          {FLASHING_WORDS[facts.floor.flashing]}
          {facts.raised.flashing && <span className="text-muted-foreground"> (it says {FLASHING_WORDS[declaredFlashing].toLowerCase()})</span>}
          {facts.flashing.map((reason) => (
            <span key={reason} className="block text-xs text-muted-foreground">
              {reason}
            </span>
          ))}
        </dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">Motion</dt>
        <dd>
          {MOTION_WORDS[facts.floor.motion]}
          {facts.raised.motion && <span className="text-muted-foreground"> (it says {MOTION_WORDS[declaredMotion].toLowerCase()})</span>}
          {facts.motion.map((reason) => (
            <span key={reason} className="block text-xs text-muted-foreground">
              {reason}
            </span>
          ))}
          {reduced && <span className="block text-xs text-muted-foreground">Reduced motion is on: the preview moves more calmly than it will for others.</span>}
        </dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">Load (estimate)</dt>
        <dd>
          {loadWord(load.cost)}, {Math.round(load.cost)} of 100 for “Balanced”
          {load.heaviest.length > 0 && <span className="block text-xs text-muted-foreground">Heaviest: {load.heaviest.map((h) => `${h.name} (${Math.round(h.cost)})`).join(", ")}</span>}
        </dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">On this device</dt>
        <dd data-testid="viz-edit-measured">
          {stats && stats.fps > 0 ? (
            <>
              {Math.round(stats.fps)} frames a second, {stats.frameMs.toFixed(1)} ms a frame
              {stats.gpuMs !== null && `, ${stats.gpuMs.toFixed(1)} ms on the graphics card`}
              <span className="block text-xs text-muted-foreground">
                {stats.backend === "canvas2d" ? "Drawn without WebGL" : stats.backend === "lite" ? "Lightweight picture" : "WebGL 2"}
                {stats.reduced && ", quality lowered to keep up"}
              </span>
            </>
          ) : (
            <span className="text-muted-foreground">Measured once the preview runs.</span>
          )}
        </dd>
      </div>
    </dl>
  );
  return (
    // A column of flex items, not a grid: a sticky grid item only moves within its own row.
    <div className="flex min-w-0 flex-col gap-3">
      <section aria-label="Preview" className={cn(sticky && "sticky top-0 z-20 -mx-1 bg-background px-1 pb-1")}>
        <div className={cn("relative aspect-video w-full overflow-hidden rounded-lg border border-border bg-black", sticky && "mx-auto max-w-[calc(32vh*16/9)]")}>
          <div ref={stageRef} role="img" aria-label={`Preview of ${name || "the preset"}`} className="absolute inset-0" data-testid="viz-edit-preview" />
          {handles && !compact && <TransformHandles name={handles.name} transform={handles.transform} onChange={handles.onChange} />}
          {problem && <p className="absolute inset-x-0 bottom-0 bg-black/70 px-3 py-2 text-sm text-white">{problem}</p>}
          {waiting && (
            <div className="absolute inset-x-0 top-0 flex flex-wrap items-center justify-between gap-2 bg-black/75 px-3 py-2 text-sm text-white">
              <span>The code of this preset isn&apos;t run until you say so.</span>
              <Button type="button" size="sm" variant="secondary" onClick={onRun} data-testid="viz-preview-run">
                <Play className="size-4" aria-hidden />
                Run
              </Button>
            </div>
          )}
        </div>
      </section>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div role="radiogroup" aria-label="What the preview reacts to" className="inline-flex rounded-md border border-border p-0.5">
          {(["song", "sample"] as const).map((s) => (
            <button
              key={s}
              type="button"
              role="radio"
              aria-checked={signal === s}
              onClick={() => onSignal(s)}
              onKeyDown={(e) => {
                if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
                  e.preventDefault();
                  onSignal(s === "song" ? "sample" : "song");
                  const next = e.currentTarget.parentElement?.querySelector<HTMLButtonElement>(`[data-signal="${s === "song" ? "sample" : "song"}"]`);
                  next?.focus();
                }
              }}
              tabIndex={signal === s ? 0 : -1}
              data-signal={s}
              className={cn("rounded-[5px] px-3 py-1 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring", signal === s ? "bg-secondary font-medium text-secondary-foreground" : "text-muted-foreground hover:text-foreground")}
            >
              {s === "song" ? "Your music" : "Sample signal"}
            </button>
          ))}
        </div>
        <p className="text-xs text-muted-foreground" aria-live="polite">
          {basisWords(signal, hubStatus)}
        </p>
      </div>
      {signal === "sample" && <SampleControls clock={sample} />}

      {!compact &&
        (sticky ? (
          // One column: folded to a line, so the parts of the editor come sooner.
          <details className="rounded-md border border-border px-3 py-2 text-sm">
            <summary className="cursor-pointer rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring">
              {FLASHING_WORDS[facts.floor.flashing]} · {MOTION_WORDS[facts.floor.motion]} · {loadWord(load.cost)} to draw
              {(facts.raised.flashing || facts.raised.motion) && " · marked higher when it's saved"}
            </summary>
            <div className="pt-3">{factList}</div>
          </details>
        ) : (
          factList
        ))}
      {after}
    </div>
  );
}

"use client";

/**
 * Sonara Visualizer (Phase 44), editor: the live preview. One stage (one graphics context) for the editor, fed either by the
 * page's analysis of what plays (`pageHub()`, shared with the player) or by the engine's sample signal on a clock of its own
 * that the person scrubs. The engine is loaded here with `import()`, never with the page.
 *
 * `LiveFeed` lets meters, wires and the band picker read the same analysis frame the picture uses, on the engine's one loop,
 * without React rendering every frame.
 */
import { useEffect, useRef, useState } from "react";
import type { AnalysisFrame } from "@/lib/visualizer/analysis/frame";
import type { AnalysisHub, HubStatus } from "@/lib/visualizer/analysis/hub";
import type { AnalysisNeeds, Clock } from "@/lib/visualizer/analysis/sources/types";
import type { SafetySettings } from "@/lib/visualizer/render/safety-settings";
import type { Stage, StageStats, StageStatus } from "@/lib/visualizer/render/stage";
import type { StageMedia } from "@/lib/visualizer/render/types";
import type { PresetDocument } from "@/lib/visualizer/scene/types";
import { pageHub } from "@/lib/viz-app/hub";

type Engine = typeof import("@/lib/visualizer");

export const SAMPLE_SECONDS = 64;
/** Places in the sample signal worth looking at (its arrangement in `analysis/sources/demo.ts`). */
export const SAMPLE_MARKS = [
  { at: 2, label: "Beat" },
  { at: 17, label: "Quiet part" },
  { at: 24, label: "Build-up" },
  { at: 28, label: "Drop" },
  { at: 50, label: "Outro" },
] as const;

/** The sample signal's clock: it runs or stands where the person put it. */
export class SampleClock implements Clock {
  private at = 28;
  private since = 0;
  private running = true;
  private listeners = new Set<() => void>();

  constructor(private readonly now: () => number = () => performance.now()) {
    this.since = this.now();
  }
  position(): number {
    const t = this.running ? this.at + (this.now() - this.since) / 1000 : this.at;
    return ((t % SAMPLE_SECONDS) + SAMPLE_SECONDS) % SAMPLE_SECONDS;
  }
  duration = () => SAMPLE_SECONDS;
  playing = () => this.running;
  rate = () => 1;
  trackId = () => "sample";
  audible = () => true;
  seek(seconds: number): void {
    this.at = Math.max(0, Math.min(SAMPLE_SECONDS - 0.01, seconds));
    this.since = this.now();
    this.tell();
  }
  setPlaying(on: boolean): void {
    if (on === this.running) return;
    this.at = this.position();
    this.since = this.now();
    this.running = on;
    this.tell();
  }
  onChange(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }
  private tell() {
    for (const l of this.listeners) l();
  }
}

export type LiveListener = (frame: AnalysisFrame, now: number) => void;

/** Frames of the preview's analysis for whoever shows them; nothing runs while nobody listens. */
export class LiveFeed {
  private hub: AnalysisHub | null = null;
  private engine: Engine | null = null;
  private readonly listeners = new Map<symbol, { listener: LiveListener; needs: AnalysisNeeds }>();
  private sub: { setNeeds(n: AnalysisNeeds): void; stop(): void } | null = null;
  private entry: { wake(): boolean; remove(): void } | null = null;
  private readonly changes = new Set<() => void>();

  attach(engine: Engine | null, hub: AnalysisHub | null): void {
    this.sub?.stop();
    this.sub = null;
    this.engine = engine;
    this.hub = hub;
    this.again();
    for (const c of this.changes) c();
  }

  get ready(): boolean {
    return this.hub !== null;
  }

  /** Whether there is a feed at all, and when that changes. */
  onReady(listener: () => void): () => void {
    this.changes.add(listener);
    return () => this.changes.delete(listener);
  }

  listen(listener: LiveListener, needs: AnalysisNeeds = { levels: true }): () => void {
    const key = Symbol("listener");
    this.listeners.set(key, { listener, needs });
    this.again();
    return () => {
      this.listeners.delete(key);
      this.again();
    };
  }

  private again(): void {
    const { hub, engine } = this;
    if (!hub || !engine || this.listeners.size === 0) {
      this.sub?.stop();
      this.sub = null;
      this.entry?.remove();
      this.entry = null;
      return;
    }
    const needs: AnalysisNeeds = {};
    for (const { needs: n } of this.listeners.values()) for (const [k, v] of Object.entries(n)) if (v) (needs as Record<string, unknown>)[k] = typeof v === "number" ? Math.max(Number((needs as Record<string, unknown>)[k] ?? 0), v) : true;
    if (this.sub) this.sub.setNeeds(needs);
    else this.sub = hub.subscribe(needs);
    if (!this.entry) {
      this.entry = engine.windowTicker().add({
        maxFps: 30,
        tick: (now, hidden) => {
          if (hidden || !this.hub) return this.listeners.size > 0;
          const frame = this.hub.frame(now);
          for (const { listener } of this.listeners.values()) {
            try {
              listener(frame, now);
            } catch {
              // a meter that fails draws nothing; the picture goes on
            }
          }
          return this.listeners.size > 0;
        },
      });
    }
    this.entry.wake();
  }

  dispose(): void {
    this.listeners.clear();
    this.attach(null, null);
  }
}

export interface PreviewState {
  engine: Engine | null;
  stage: Stage | null;
  hub: AnalysisHub | null;
  status: StageStatus | null;
  hubStatus: HubStatus | null;
  stats: StageStats | null;
  /** The engine couldn't be loaded. */
  failed: boolean;
}

interface Options {
  signal: "song" | "sample";
  sample: SampleClock;
  safety: SafetySettings;
  feed: LiveFeed;
  media: Partial<StageMedia>;
}

/** Loads the engine once, and runs a stage in `container` for the chosen signal. */
export function usePreviewStage(container: HTMLDivElement | null, { signal, sample, safety, feed, media }: Options): PreviewState {
  const [state, setState] = useState<PreviewState>({ engine: null, stage: null, hub: null, status: null, hubStatus: null, stats: null, failed: false });
  const safetyRef = useRef(safety);
  const mediaRef = useRef(media);
  useEffect(() => {
    safetyRef.current = safety;
    mediaRef.current = media;
  });

  useEffect(() => {
    if (!container) return;
    let gone = false;
    let stage: Stage | null = null;
    let own: AnalysisHub | null = null;
    let unwatch: (() => void) | null = null;
    let timer: ReturnType<typeof setInterval> | null = null;
    void (async () => {
      try {
        const engine = await import("@/lib/visualizer");
        const hub = signal === "song" ? await pageHub() : new engine.AnalysisHub({ clock: sample, sources: [engine.createDemoSource()] });
        if (signal === "sample") {
          own = hub;
          hub.force("demo");
        }
        if (gone) {
          own?.dispose();
          return;
        }
        const caps = engine.capabilities();
        stage = engine.createStage(container, {
          hub,
          quality: engine.suggestedProfile(caps),
          adaptive: true,
          safety: safetyRef.current,
          media: mediaRef.current,
          onStatus: (status) => !gone && setState((s) => ({ ...s, status })),
        });
        unwatch = hub.onStatus((hubStatus) => !gone && setState((s) => ({ ...s, hubStatus })));
        feed.attach(engine, hub);
        timer = setInterval(() => !gone && stage && setState((s) => ({ ...s, stats: stage!.stats() })), 1000);
        setState((s) => ({ ...s, engine, stage, hub, status: stage!.status, failed: false }));
      } catch {
        if (!gone) setState((s) => ({ ...s, failed: true }));
      }
    })();
    return () => {
      gone = true;
      if (timer) clearInterval(timer);
      unwatch?.();
      feed.attach(null, null);
      stage?.dispose();
      own?.dispose();
      setState((s) => ({ ...s, stage: null, hub: null, status: null, hubStatus: null, stats: null }));
    };
  }, [container, signal, sample, feed]);

  // Settings and media while it runs.
  useEffect(() => state.stage?.setSafety(safety), [state.stage, safety]);
  useEffect(() => state.stage?.setMedia(media), [state.stage, media]);
  return state;
}

/**
 * Shows the document: the first time with `show`, then as edits with `update`, at most once per frame however fast a
 * slider moves. Resolves the problems the stage found (compiler lines of code layers among them).
 */
export function useShown(stage: Stage | null, doc: PresetDocument, ref: string | null, onProblems: (problems: NonNullable<Awaited<ReturnType<Stage["show"]>>["problems"]>, error: string | null) => void) {
  const shown = useRef<Stage | null>(null);
  const frame = useRef(0);
  const report = useRef(onProblems);
  useEffect(() => {
    report.current = onProblems;
  });
  useEffect(() => {
    if (!stage) return;
    cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => {
      // Until a first show worked, every change is a show: a preset that couldn't be shown gets another try.
      const first = shown.current !== stage;
      const done = first ? stage.show(doc, { ref: ref ?? undefined, deliberate: true }) : stage.update(doc);
      void done.then((result) => {
        if (result.superseded) return;
        if (first && result.shown) shown.current = stage;
        report.current(result.problems, result.error?.message ?? null);
      });
    });
    return () => cancelAnimationFrame(frame.current);
  }, [stage, doc, ref]);
}

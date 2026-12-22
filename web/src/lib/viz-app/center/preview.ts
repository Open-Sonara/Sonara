/**
 * Sonara Visualizer (Phase 44), U2: the gallery's live preview. One picture at a time, on one stage (one graphics context
 * for all previews of the page, decisions §3): a card asks, the stage moves its canvas there; another card asks, it moves
 * on. Nothing of the engine is loaded before the first preview, the stage stops drawing as soon as the card lets go, and
 * it's disposed after a while without previews or when the page goes.
 *
 * It reacts to the song that plays in this page when the player's sound goes through this page; otherwise to the engine's
 * sample signal, and says so ("Sample music"): a preview never passes made-up sound off as the song. It never touches the
 * player: the page's hub only listens.
 *
 * The same stage makes the still pictures of imported presets (`still`), off screen, with the sample signal.
 * Not desktop-synced; no `next/*` imports.
 */
import { VIZ_API } from "../api";
import type { PresetRef } from "../types";

type Engine = typeof import("@/lib/visualizer");
type Stage = import("@/lib/visualizer").Stage;
type Hub = import("@/lib/visualizer").AnalysisHub;
type SafetySettings = import("@/lib/visualizer").SafetySettings;
type StageMedia = import("@/lib/visualizer").StageMedia;

export type PreviewBasis = "song" | "sample";

export interface PreviewState {
  phase: "loading" | "running" | "still" | "failed";
  basis: PreviewBasis;
  /** A sentence for people when it can't move or can't be shown. */
  reason: string | null;
}

export interface PreviewRequest {
  container: HTMLElement;
  ref: PresetRef | null;
  /** The document, loaded when the preview starts. */
  load: () => Promise<unknown>;
  /** The person's own values of its controls. */
  controls?: Readonly<Record<string, unknown>>;
  /** Somebody asked for exactly this one (a click): with reduced motion it then moves slowly instead of standing still. */
  deliberate: boolean;
  safety?: Partial<Record<keyof SafetySettings, unknown>> | null;
  onState?(state: PreviewState): void;
}

/** What the page knows about the song that plays here, read when a preview starts. */
export interface PreviewSong {
  playing: boolean;
  track: StageMedia["track"];
  artworkUrl: string | null;
}

let engine: Promise<Engine> | null = null;
const loadEngine = () =>
  (engine ??= import("@/lib/visualizer").catch((error: unknown) => {
    engine = null; // a file that didn't load is asked for again next time
    throw error;
  }));

/** Where the sample signal starts: its drop, where there is most to see. */
const SAMPLE_FROM_S = 28;
const IDLE_DISPOSE_MS = 30_000;
const SAMPLE_TRACK = { id: "sample", title: "Sample music", artist: "Sonara", album: null, durationS: 64 } as const;

function sampleClock() {
  const started = performance.now();
  return {
    position: () => (SAMPLE_FROM_S + (performance.now() - started) / 1000) % 64,
    duration: () => 64,
    playing: () => true,
    rate: () => 1,
    trackId: () => "sample",
    audible: () => true,
  };
}

async function decode(url: string | null): Promise<HTMLImageElement | null> {
  if (!url) return null;
  const image = new Image();
  image.decoding = "async";
  image.src = url;
  try {
    await image.decode();
    return image;
  } catch {
    return null;
  }
}

async function picture(id: string): Promise<ImageBitmap | null> {
  const uuid = /^asset:([0-9a-f-]{36})$/i.exec(id)?.[1];
  if (!uuid || typeof createImageBitmap !== "function") return null;
  try {
    const response = await fetch(`/api/v1${VIZ_API}/images/${uuid}`, { credentials: "same-origin" });
    return response.ok ? await createImageBitmap(await response.blob()) : null;
  } catch {
    return null;
  }
}

/** The song of this page's player, for previews; set by the gallery (which reads the player's stores). */
let songOf: () => PreviewSong = () => ({ playing: false, track: null, artworkUrl: null });

export function setPreviewSong(read: () => PreviewSong): void {
  songOf = read;
}

class Previews {
  private stage: Stage | null = null;
  private basis: PreviewBasis = "sample";
  private sampleHub: Hub | null = null;
  private owner: PreviewRequest | null = null;
  private idle: ReturnType<typeof setTimeout> | null = null;
  private users = 0;
  private hubOf: (() => Promise<Hub>) | null = null;

  /** The page's analysis (`lib/viz-app/hub.ts`); given by the gallery so this file doesn't load the player's stores. */
  useHub(hub: () => Promise<Hub>): void {
    this.hubOf = hub;
  }

  /** A gallery is open: the stage may stay between previews. The last one to go disposes it. */
  hold(): () => void {
    this.users += 1;
    return () => {
      this.users -= 1;
      if (this.users <= 0) this.dispose();
    };
  }

  /** Shows a preset in the request's container; whoever asked before lets go of the picture. */
  async play(request: PreviewRequest): Promise<void> {
    this.cancelIdle();
    this.owner = request;
    const report = (state: Omit<PreviewState, "basis">) => this.owner === request && request.onState?.({ ...state, basis: this.basis });
    report({ phase: "loading", reason: null });
    try {
      const [vis, raw] = await Promise.all([loadEngine(), request.load()]);
      if (this.owner !== request) return;
      const stage = await this.stageFor(vis, request);
      if (this.owner !== request) return;
      stage.attach(request.container);
      stage.resume();
      const result = await stage.show(raw, { ...(request.ref ? { ref: request.ref } : {}), deliberate: request.deliberate });
      if (this.owner !== request || result.superseded) return;
      if (!result.shown) return void report({ phase: "failed", reason: result.error?.message ?? "This preset can’t be shown here." });
      for (const [id, value] of Object.entries(request.controls ?? {})) stage.setControl(id, value as never);
      const status = stage.status;
      report({ phase: status.state === "still" ? "still" : status.state === "stopped" ? "failed" : "running", reason: status.reason });
    } catch (error) {
      report({ phase: "failed", reason: error instanceof Error && error.message ? error.message : "The preview couldn’t start." });
    }
  }

  /** The owner's picture goes; the stage rests until the next preview, and is disposed if none comes. */
  stop(request: PreviewRequest): void {
    if (this.owner !== request) return;
    this.owner = null;
    this.stage?.attach(null);
    this.stage?.pause();
    this.cancelIdle();
    this.idle = setTimeout(() => this.dispose(), IDLE_DISPOSE_MS);
  }

  /** A control of the preset that shows, live (the adjust panel). */
  setControl(request: PreviewRequest, id: string, value: unknown): void {
    if (this.owner === request) this.stage?.setControl(id, value as never);
  }

  /**
   * A still picture of a preset (640 × 360, PNG), drawn here with the sample signal after a moment of running, for presets
   * that have none yet. Null when this browser can't make one (no graphics, the lightweight picture).
   */
  async still(raw: unknown, ref: PresetRef | null = null, seconds = 1.6): Promise<Blob | null> {
    const box = document.createElement("div");
    // Off screen but laid out, so the stage has a size; the stage is told it's seen.
    box.style.cssText = "position:fixed;left:-10000px;top:0;width:640px;height:360px;pointer-events:none;";
    box.setAttribute("aria-hidden", "true");
    document.body.appendChild(box);
    const request: PreviewRequest = { container: box, ref, load: async () => raw, deliberate: true };
    try {
      const vis = await loadEngine();
      this.owner = request;
      const stage = await this.stageFor(vis, request, true);
      stage.attach(box);
      stage.resume();
      const shown = await stage.show(raw, { ...(ref ? { ref } : {}), deliberate: true });
      if (!shown.shown || this.owner !== request) return null;
      await new Promise((resolve) => setTimeout(resolve, seconds * 1000));
      if (this.owner !== request) return null;
      return await stage.capture({ width: 640, height: 360 });
    } catch {
      return null;
    } finally {
      this.stop(request);
      box.remove();
    }
  }

  private async stageFor(vis: Engine, request: PreviewRequest, sample = false): Promise<Stage> {
    const song = sample ? { playing: false, track: null, artworkUrl: null } : songOf();
    const basis: PreviewBasis = song.playing && this.hubOf ? "song" : "sample";
    const safety = vis.cleanSafety(request.safety);
    if (this.stage && this.basis === basis) {
      this.stage.setSafety(safety);
      await this.dress(this.stage, song, basis);
      return this.stage;
    }
    this.disposeStage();
    this.basis = basis;
    let hub: Hub;
    if (basis === "song") hub = await this.hubOf!();
    else {
      this.sampleHub ??= new vis.AnalysisHub({ clock: sampleClock(), sources: [vis.createDemoSource()] });
      this.sampleHub.force("demo");
      hub = this.sampleHub;
    }
    const stage = vis.createStage(request.container, {
      hub,
      quality: "balanced",
      adaptive: true,
      safety,
      media: { image: picture },
      // A preview off screen (the still) is still wanted.
      env: sample ? { observeView: (_element, listener) => (listener(true), () => undefined) } : undefined,
      onStatus: (status) => {
        const owner = this.owner;
        if (!owner || status.ref !== (owner.ref ?? null)) return;
        const phase = status.state === "still" ? "still" : status.state === "stopped" ? "failed" : status.state === "running" ? "running" : null;
        if (phase) owner.onState?.({ phase, basis: this.basis, reason: status.reason });
      },
    });
    this.stage = stage;
    await this.dress(stage, song, basis);
    return stage;
  }

  private async dress(stage: Stage, song: PreviewSong, basis: PreviewBasis): Promise<void> {
    if (basis === "sample") return void stage.setMedia({ track: { ...SAMPLE_TRACK }, artwork: null, artworkUrl: null, lyrics: null });
    const artwork = await decode(song.artworkUrl);
    stage.setMedia({ track: song.track, artwork, artworkUrl: song.artworkUrl, lyrics: null });
  }

  private cancelIdle(): void {
    if (this.idle !== null) clearTimeout(this.idle);
    this.idle = null;
  }

  private disposeStage(): void {
    this.stage?.dispose();
    this.stage = null;
  }

  dispose(): void {
    this.cancelIdle();
    this.owner = null;
    this.disposeStage();
    this.sampleHub?.dispose();
    this.sampleHub = null;
  }
}

/** The page's previews (one window, one stage for all of them). */
export const previews = new Previews();

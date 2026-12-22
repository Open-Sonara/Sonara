/**
 * Sonara Visualizer (Phase 44): the moving part of an overlay's page (`/overlay#viz_…`): what to draw comes from
 * `GET /public/visualizer/overlay`, what moves with the music over `/ws/visualizer` (`createOverlayLink`). Frames go into the
 * engine's remote source; the picture is drawn without a background, with the owner's safety settings and the flash limiter
 * on (others watch the stream). Nothing is shown that the server didn't send: it decides what may leave it, and sends
 * `state: null` when nothing may.
 *
 * The page loads this file with `import()`, so nothing of the engine is in its first load. Everything is let go by `stop()`;
 * nothing grows while it runs (one cover, one set of lyrics, one preset at a time). Not desktop-synced; no `next/*` imports.
 */
import { AnalysisHub, type Subscription } from "@/lib/visualizer/analysis/hub";
import { createRemoteSource } from "@/lib/visualizer/analysis/sources/remote";
import { loadBuiltin } from "@/lib/visualizer/presets/index";
import { qualityOf } from "@/lib/visualizer/render/quality";
import { cleanSafety } from "@/lib/visualizer/render/safety";
import { createStage, type Stage, type StageEnv } from "@/lib/visualizer/render/stage";
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { applyControls } from "@/lib/visualizer/scene/controls";
import { accessibilityFloor } from "@/lib/visualizer/scene/floor";
import { normalize } from "@/lib/visualizer/scene/normalize";
import type { ParamValue } from "@/lib/visualizer/scene/schema";
import type { PresetDocument } from "@/lib/visualizer/scene/types";
import type { OverlayLyrics, OverlayOptions, OverlayPage } from "../displays/types";
import { createOverlayLink, type DisplayLinkOptions, type OverlayLink } from "../live/display-link";
import { CLOSE, type Stream, type WireState, type WireTrack } from "../live/protocol";
import { browserTimers, type Timers } from "../live/socket";
import { artworkPath, imagePath, loadOverlayBlob, loadOverlayLyrics, loadOverlayPage, OverlayGone, type Fetcher } from "./public-api";

/** A preset that flashes strongly never goes out to a stream by itself; this one is drawn instead. */
const SAFE_FALLBACK = "builtin:aurora";
/** A page the server didn't answer is asked for again after this long, at most. */
const RETRY_MAX_MS = 60_000;
/** Lyrics of a song that just began may not be there yet: asked once more after this long. */
const LYRICS_AGAIN_MS = 1200;

export interface OverlayView {
  phase: "loading" | "ready" | "gone" | "trouble";
  options: OverlayOptions | null;
  state: WireState | null;
  track: WireTrack | null;
  /** An address of this page for the decoded cover (an object URL), or null. */
  artwork: string | null;
  lyrics: OverlayLyrics | null;
  /** The colors text may use: the player's, the preset's or the overlay's own. */
  colors: string[];
  /** The player's position now, moved on by itself, in seconds. */
  position(): number;
  /** The name of what's drawn, and why another one is drawn instead (for the builder's preview). */
  preset: { name: string | null; note: string | null };
}

export interface OverlayHooks {
  onView(view: OverlayView): void;
  env?: Partial<StageEnv>;
  link?: Partial<Pick<DisplayLinkOptions, "socket" | "timers" | "wall" | "perf" | "url" | "online">>;
  fetch?: Fetcher;
  perf?: () => number;
  /** An image from a blob; tests give their own. */
  decode?: (blob: Blob) => Promise<ImageBitmap | null>;
  objectUrl?: { create(blob: Blob): string; revoke(url: string): void };
}

export interface OverlayRun {
  /** Where the picture goes (the element "visual"), or null when there is none. */
  mount(container: HTMLElement | null): void;
  /** Bars of the spectrum drawn into this canvas until the returned function is called. */
  spectrum(canvas: HTMLCanvasElement, color: () => string): () => void;
  /** OBS hid the source (`obsSourceVisibleChanged`), or showed it again. */
  visible(shown: boolean): void;
  /** Options that aren't saved yet, for the builder's preview: how it looks, never what may be shown. */
  preview(options: OverlayOptions | null): void;
  stop(): void;
}

const isRef = (value: unknown): value is string => typeof value === "string" && /^(builtin|preset):/.test(value);
const strong = (doc: PresetDocument) => doc.accessibility.flashing === "strong" || accessibilityFloor(doc.scene, CATALOG).flashing === "strong";
const PROFILE = { low: "low", balanced: "balanced", high: "high" } as const;

async function decodeBlob(blob: Blob): Promise<ImageBitmap | null> {
  try {
    return typeof createImageBitmap === "function" ? await createImageBitmap(blob) : null;
  } catch {
    return null;
  }
}

/** The receiver's id for this tab (sessionStorage): a reload is the same overlay, a second tab another. */
function overlayId(): string | undefined {
  try {
    return sessionStorage.getItem("sonara.visualizer.overlay") ?? undefined;
  } catch {
    return undefined;
  }
}

function keepId(id: string): void {
  try {
    sessionStorage.setItem("sonara.visualizer.overlay", id);
  } catch {
    // only a reconnect counts as another overlay for a moment
  }
}

export function startOverlay(token: string, hooks: OverlayHooks): OverlayRun {
  const timers: Timers = hooks.link?.timers ?? browserTimers;
  const perf = hooks.perf ?? (() => performance.now());
  const decode = hooks.decode ?? decodeBlob;
  const urls = hooks.objectUrl ?? { create: (blob: Blob) => URL.createObjectURL(blob), revoke: (url: string) => URL.revokeObjectURL(url) };
  const remote = createRemoteSource({ now: perf });
  let stopped = false;
  let phase: OverlayView["phase"] = "loading";
  let page: OverlayPage | null = null;
  let previewed: OverlayOptions | null = null;
  let link: OverlayLink | null = null;
  let offLink: (() => void)[] = [];
  let hub: AnalysisHub | null = null;
  let stage: Stage | null = null;
  let container: HTMLElement | null = null;
  let shown = true;
  let retry: unknown = null;
  let tries = 0;
  const abort = new AbortController();

  const options = (): OverlayOptions | null => previewed ?? page?.options ?? null;

  // --- the page ---------------------------------------------------------------------------------------------------------

  async function load(): Promise<void> {
    if (stopped) return;
    try {
      const got = await loadOverlayPage(token, abort.signal, hooks.fetch);
      if (stopped) return;
      tries = 0;
      const first = page === null;
      page = got;
      phase = "ready";
      if (first) connect();
      else link?.subscribe(streamsOf(got.options), hzOf(got.options));
      void choose();
      void song();
      applyLook();
      emit();
    } catch (error) {
      if (stopped || abort.signal.aborted) return;
      phase = error instanceof OverlayGone ? "gone" : page ? phase : "trouble";
      if (error instanceof OverlayGone) teardown();
      emit();
      tries += 1;
      retry = timers.setTimeout(() => void load(), error instanceof OverlayGone ? RETRY_MAX_MS : Math.min(RETRY_MAX_MS, 2000 * 2 ** Math.min(5, tries - 1)));
    }
  }

  const streamsOf = (o: OverlayOptions): Stream[] => {
    const wanted: Stream[] = ["state", "palette", "levels", "bands", "beats"];
    return o.preset === null ? [...wanted, "preset"] : wanted;
  };
  const hzOf = (o: OverlayOptions) => Math.max(10, Math.min(30, o.fps));

  function connect(): void {
    if (!page || link) return;
    const id = overlayId();
    link = createOverlayLink({ token, ...(id ? { id } : {}), streams: streamsOf(page.options), hz: hzOf(page.options), ...hooks.link });
    keepId(link.id);
    offLink = [
      link.attach(remote),
      link.onChange((snap) => {
        if (snap.link === "stopped" && (snap.code === CLOSE.UNAUTHENTICATED || snap.code === CLOSE.FORBIDDEN)) {
          // A new address was made, or it was switched off for good: the page asks again later.
          phase = "gone";
          teardown();
          retry = timers.setTimeout(() => void load(), RETRY_MAX_MS);
          emit();
          return;
        }
        void choose();
        void song();
        applyLook();
        emit();
      }),
      link.onCommand((command) => {
        if (command.action === "reload") void load();
      }),
    ];
    hub = new AnalysisHub({ clock: link.clock, sources: [remote] });
    link.start();
    build();
  }

  /** Stops what moves with the music: nothing more is drawn or heard of until it works again. */
  function teardown(): void {
    for (const off of offLink) off();
    offLink = [];
    link?.stop();
    link = null;
    stage?.dispose();
    stage = null;
    hub?.dispose();
    hub = null;
    page = null;
    shownKey = "";
    trackKey = null;
    setArtwork(null);
    lyrics = null;
  }

  // --- the picture --------------------------------------------------------------------------------------------------------

  function build(): void {
    const o = options();
    if (!hub || !container || !o || stage) return;
    stage = createStage(container, {
      hub,
      quality: qualityOf(PROFILE[o.quality] ?? "balanced", { maxFps: o.fps }),
      transparent: o.transparent,
      shared: true,
      adaptive: true,
      safety: cleanSafety(page?.safety),
      env: hooks.env,
    });
    stage.setMedia({ image: image });
    if (!shown) stage.pause();
    shownKey = "";
    void choose();
    applyMedia();
  }

  async function image(id: string): Promise<ImageBitmap | null> {
    const path = imagePath(id);
    if (!path) return null;
    const blob = await loadOverlayBlob(token, path, abort.signal, hooks.fetch);
    return blob ? decode(blob) : null;
  }

  let shownKey = "";
  let turn = 0;
  let base: PresetDocument | null = null;
  let presetWords: OverlayView["preset"] = { name: null, note: null };

  /** The player's preset of the person's own that the page was asked again for (once per preset). */
  let askedFor: string | null = null;

  function wanted(): { ref: string | null; doc: unknown; controls: Record<string, ParamValue>; name: string | null } {
    const o = options();
    const served = page?.preset ?? null;
    const own = o?.preset ?? null;
    const controls = (o?.controls ?? {}) as Record<string, ParamValue>;
    if (own) return own === served?.ref ? { ref: own, doc: served.document, controls, name: served.name } : { ref: own, doc: null, controls, name: null };
    const theirs = link?.snapshot().preset;
    if (theirs && isRef(theirs.ref) && theirs.ref !== served?.ref) {
      if (theirs.ref.startsWith("builtin:") || theirs.document) return { ref: theirs.ref, doc: theirs.document ?? null, controls: theirs.controls as Record<string, ParamValue>, name: null };
      // A preset of the person's: the server sends its document with the page.
      if (askedFor !== theirs.ref && page) {
        askedFor = theirs.ref;
        void load();
      }
    }
    return { ref: served?.ref ?? null, doc: served?.document ?? null, controls: (served?.controls ?? {}) as Record<string, ParamValue>, name: served?.name ?? null };
  }

  async function choose(): Promise<void> {
    if (!stage) return;
    const want = wanted();
    const key = JSON.stringify([want.ref, want.doc ? true : false, want.controls]);
    if (key === shownKey) return;
    shownKey = key;
    const mine = ++turn;
    let doc: PresetDocument | null = null;
    let name = want.name;
    let note: string | null = null;
    if (want.doc) doc = normalize(want.doc).doc ?? null;
    else if (want.ref?.startsWith("builtin:")) doc = await loadBuiltin(want.ref.slice(8)).catch(() => null);
    else if (want.ref) note = "This preset is drawn once the overlay is saved.";
    if (mine !== turn || stopped || !stage) return;
    if (doc && Object.keys(want.controls).length) doc = applyControls(doc, want.controls, CATALOG);
    if (doc && strong(doc)) {
      note = `${name ?? doc.meta.name} flashes strongly, which an overlay never shows by itself.`;
      doc = null;
    }
    if (!doc) {
      doc = await loadBuiltin(SAFE_FALLBACK.slice(8)).catch(() => null);
      name = null;
      if (mine !== turn || stopped || !stage || !doc) return;
    }
    base = doc;
    presetWords = { name: name ?? doc.meta.name, note };
    applyLook();
    await stage.show(doc, { ref: want.ref ?? undefined, deliberate: false });
    emit();
  }

  function colors(): string[] {
    const o = options();
    if (!o) return [];
    if (o.palette === "custom" && o.colors.length) return o.colors;
    if (o.palette === "preset") return base?.scene.palette.colors ?? [];
    return link?.snapshot().palette?.colors ?? page?.palette?.colors ?? base?.scene.palette.colors ?? [];
  }

  function applyLook(): void {
    if (!stage || !base) return;
    const list = colors();
    const o = options();
    if (o?.palette !== "preset" && list.length >= 2) stage.setPalette({ ...base.scene.palette, source: "custom", colors: list.slice(0, 6), behavior: "fixed" });
    else stage.setPalette(null);
  }

  // --- the song ----------------------------------------------------------------------------------------------------------

  let trackKey: string | null = null;
  let artwork: string | null = null;
  let artworkImage: ImageBitmap | null = null;
  let lyrics: OverlayLyrics | null = null;
  let songAbort: AbortController | null = null;

  function setArtwork(url: string | null, decoded: ImageBitmap | null = null): void {
    if (artwork) urls.revoke(artwork);
    artworkImage?.close?.();
    artwork = url;
    artworkImage = decoded;
  }

  function current(): { state: WireState | null; track: WireTrack | null } {
    const snap = link?.snapshot();
    if (snap && snap.link !== "idle" && snap.link !== "connecting") return { state: snap.state, track: snap.state ? snap.track : null };
    return { state: (page?.state as WireState | null) ?? null, track: page?.state ? (page.track as WireTrack | null) : null };
  }

  async function song(): Promise<void> {
    const { track } = current();
    const key = track?.key ?? null;
    if (key === trackKey) return;
    trackKey = key;
    songAbort?.abort();
    const mine = new AbortController();
    songAbort = mine;
    setArtwork(null);
    lyrics = null;
    applyMedia();
    emit();
    if (!key || !page) return;
    const show = page.options.show;
    const [blob, words] = await Promise.all([
      show.artwork && track?.artwork ? loadOverlayBlob(token, artworkPath(key), mine.signal, hooks.fetch) : Promise.resolve(null),
      show.lyrics ? lyricsOf(key, mine.signal) : Promise.resolve(null),
    ]);
    if (mine.signal.aborted || stopped) return;
    const decoded = blob ? await decode(blob) : null;
    if (mine.signal.aborted || stopped) {
      decoded?.close?.();
      return;
    }
    setArtwork(blob ? urls.create(blob) : null, decoded);
    lyrics = words;
    applyMedia();
    emit();
  }

  async function lyricsOf(key: string, signal: AbortSignal): Promise<OverlayLyrics | null> {
    const first = await loadOverlayLyrics(token, key, signal, hooks.fetch).catch(() => null);
    if (first || signal.aborted) return first;
    await new Promise<void>((resolve) => {
      const timer = timers.setTimeout(resolve, LYRICS_AGAIN_MS);
      signal.addEventListener("abort", () => {
        timers.clearTimeout(timer);
        resolve();
      });
    });
    return signal.aborted ? null : loadOverlayLyrics(token, key, signal, hooks.fetch).catch(() => null);
  }

  function applyMedia(): void {
    if (!stage) return;
    const { state, track } = current();
    const o = options();
    const words = lyrics && o?.show.lyrics ? lyrics : null;
    stage.setMedia({
      track: track && state ? { id: track.key ?? "", title: track.title ?? "", artist: (track.artists ?? []).join(", "), album: track.album ?? null, durationS: state.duration } : null,
      artwork: artworkImage,
      artworkUrl: artwork,
      lyrics: words
        ? { synced: words.synced, lines: words.lines.map((l) => ({ start_ms: l.time_ms, text: l.text })), plain: words.plain, offsetMs: words.offset_ms, credit: words.source === "lrcred" ? "Lyrics: lrc.red" : words.source?.startsWith("lrclib") ? "Lyrics: LRCLIB" : null }
        : null,
    });
  }

  // --- the view ---------------------------------------------------------------------------------------------------------

  function position(): number {
    const clock = link?.clock;
    const p = clock?.position();
    if (typeof p === "number") return p;
    const s = page?.state;
    return s ? s.position : 0;
  }

  function emit(): void {
    if (stopped) return;
    const { state, track } = current();
    try {
      hooks.onView({ phase, options: options(), state, track, artwork, lyrics, colors: colors(), position, preset: presetWords });
    } catch {
      // only the page
    }
  }

  // --- the spectrum ------------------------------------------------------------------------------------------------------

  function spectrum(canvas: HTMLCanvasElement, color: () => string): () => void {
    const context = canvas.getContext("2d");
    let sub: Subscription | null = hub?.subscribe({ spectrum: true, levels: true }) ?? null;
    if (!context || typeof requestAnimationFrame !== "function") {
      sub?.stop();
      return () => undefined;
    }
    let handle = 0;
    let lastAt = 0;
    const draw = (now: number) => {
      handle = requestAnimationFrame(draw);
      if (!hub || !shown) return;
      sub ??= hub.subscribe({ spectrum: true, levels: true });
      const fps = options()?.fps ?? 30;
      if (now - lastAt < 1000 / fps - 2) return;
      lastAt = now;
      const width = (canvas.width = canvas.clientWidth * Math.min(2, devicePixelRatio || 1));
      const height = (canvas.height = canvas.clientHeight * Math.min(2, devicePixelRatio || 1));
      const bands = hub.frame(perf()).bands;
      context.clearRect(0, 0, width, height);
      context.fillStyle = color();
      const n = bands.length;
      const gap = Math.max(1, width / n / 5);
      const bar = width / n - gap;
      for (let i = 0; i < n; i += 1) {
        const h = Math.max(1, Math.min(1, bands[i]) * height);
        context.fillRect(i * (bar + gap) + gap / 2, height - h, bar, h);
      }
    };
    handle = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(handle);
      sub?.stop();
      sub = null;
    };
  }

  void load();

  return {
    mount(next) {
      if (next === container) return;
      stage?.dispose();
      stage = null;
      container = next;
      build();
    },
    spectrum,
    visible(next) {
      shown = next;
      if (next) stage?.resume();
      else stage?.pause();
    },
    preview(next) {
      const before = options();
      previewed = next;
      const o = options();
      if (stage && before && o && (before.fps !== o.fps || before.quality !== o.quality)) stage.setQuality(qualityOf(PROFILE[o.quality] ?? "balanced", { maxFps: o.fps }));
      if (stage && before && o && before.transparent !== o.transparent) stage.setTransparent(o.transparent);
      void choose();
      applyLook();
      applyMedia();
      emit();
    },
    stop() {
      if (stopped) return;
      stopped = true;
      abort.abort();
      songAbort?.abort();
      if (retry !== null) timers.clearTimeout(retry);
      teardown();
    },
  };
}

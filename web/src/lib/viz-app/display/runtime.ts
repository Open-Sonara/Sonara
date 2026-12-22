/**
 * Sonara Visualizer (Phase 44): the picture of a display (`/visualizer-display`): another screen of the person that follows
 * one of their players. It hears the player in the same browser over a BroadcastChannel, else over `/ws/visualizer`
 * (`createDisplayLink`); frames go into the engine's remote source, the stored analysis of the song stands in when no frames
 * come, and the position is the player's, moved on by itself. It draws the player's preset or its own, in its own quality.
 *
 * Never sound: nothing here makes an audio element or a context. The page loads this file with `import()` once the screen
 * may show the music, so nothing of the engine is in the first load. Everything that can fail is caught and becomes a
 * sentence; everything is let go by `stop()`. Nothing grows while it runs: one artwork, one analysis, one preset at a time.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { Lyrics } from "@/lib/api/types";
import { tracksApi } from "@/lib/api/endpoints";
import type { LyricsPrefs } from "@/lib/player/lyrics-display";
import { AnalysisHub } from "@/lib/visualizer/analysis/hub";
import { parseStored } from "@/lib/visualizer/analysis/codec";
import { createRemoteSource } from "@/lib/visualizer/analysis/sources/remote";
import { createStoredSource } from "@/lib/visualizer/analysis/sources/stored";
import { loadBuiltin } from "@/lib/visualizer/presets/index";
import { cleanSafety } from "@/lib/visualizer/render/safety";
import { createStage, type Stage, type StageEnv, type StageStatus } from "@/lib/visualizer/render/stage";
import type { Insets, StageMedia } from "@/lib/visualizer/render/types";
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { applyControls } from "@/lib/visualizer/scene/controls";
import { accessibilityFloor } from "@/lib/visualizer/scene/floor";
import { normalize } from "@/lib/visualizer/scene/normalize";
import type { ParamValue } from "@/lib/visualizer/scene/schema";
import type { PresetDocument } from "@/lib/visualizer/scene/types";
import { VIZ_API, vizApi } from "../api";
import { dress, wishesOf } from "../dress";
import { createDisplayLink, type DisplayLink, type DisplayLinkOptions, type ReceiverSnapshot } from "../live/display-link";
import type { Command, Stream } from "../live/protocol";
import { browserTimers, type Timers } from "../live/socket";
import { ambientInsets, stageFonts, stageLyrics } from "../media";
import { type CoverColors, paletteInputs, personPalette, themeColors } from "../palette";
import type { PresetRef, VizCapabilities, VizSettings } from "../types";
import type { DisplayOptions } from "./options";
import { displayStatus, type DisplayStatus, type PictureFacts } from "./status";

/** What a display asks for: everything a picture can use; the waveform too (the person's own screen may have it). */
export const DISPLAY_STREAMS: readonly Stream[] = ["state", "preset", "palette", "levels", "bands", "beats", "waveform"];
/** Live frames that started within this long after a track change make the stored analysis unnecessary. */
const STORED_AFTER_MS = 2500;
/** How often a stored analysis that is being made is asked for again, at most. */
const STORED_TRIES = 8;
/** A strong preset is never chosen for a screen others look at; this one is shown instead. */
const SAFE_FALLBACK = "builtin:aurora";

export interface DisplayInputs {
  userId: string;
  options: DisplayOptions;
  settings: VizSettings;
  capabilities: Pick<VizCapabilities, "stored_analysis" | "default_preset">;
  lyricsPrefs: Pick<LyricsPrefs, "word_highlight" | "estimate_words">;
  /** The system or the theme asks for less movement. */
  reducedMotion?: boolean;
}

export interface DisplayView {
  snapshot: ReceiverSnapshot;
  status: DisplayStatus;
  /** What is drawn: its name, and why another one is drawn instead of the one asked for. */
  preset: { ref: PresetRef | null; name: string | null; note: string | null };
  stage: StageStatus | null;
}

export interface DisplayHooks {
  onView(view: DisplayView): void;
  /** The Displays page or a workflow told the display something; the page keeps what it should remember. */
  onCommand?(command: Command): void;
  /** For tests: the stage's browser, the link's socket and channel, the clock. */
  env?: Partial<StageEnv>;
  link?: Partial<Pick<DisplayLinkOptions, "socket" | "channel" | "timers" | "wall" | "perf" | "url" | "online">>;
  fetchImage?(url: string, signal: AbortSignal): Promise<HTMLImageElement | ImageBitmap | null>;
  fonts?: () => Promise<StageMedia["fonts"]>;
  /** The wall clock (the status's "in N s"). */
  now?: () => number;
  /** The pictures' clock, `performance.now()`: frames are played by it. */
  perf?: () => number;
}

export interface DisplayRun {
  readonly link: DisplayLink;
  readonly stage: Stage;
  readonly hub: AnalysisHub;
  /** Settings or options changed. */
  update(inputs: Partial<DisplayInputs>): void;
  /** After a cut-off or a refusal: connect again because somebody asked. */
  connectAgain(): void;
  /** The screen went dark (a time-out) or came back. */
  rest(resting: boolean): void;
  stop(): void;
}

const isRef = (value: unknown): value is PresetRef => typeof value === "string" && /^(builtin|preset):/.test(value);

async function decodedImage(url: string, signal: AbortSignal): Promise<HTMLImageElement | null> {
  const image = new Image();
  image.decoding = "async";
  image.src = url;
  const stop = () => {
    image.src = "";
  };
  signal.addEventListener("abort", stop, { once: true });
  try {
    await image.decode();
    return signal.aborted ? null : image;
  } catch {
    return null;
  } finally {
    signal.removeEventListener("abort", stop);
  }
}

/** An image of a preset (`asset:<id>`), decoded: the person's own or one shared with them. */
async function presetImage(id: string): Promise<ImageBitmap | null> {
  const uuid = /^(?:asset:)?([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/.exec(id)?.[1];
  if (!uuid || typeof createImageBitmap !== "function") return null;
  try {
    const response = await fetch(`/api/v1/visualizer/images/${uuid}`, { credentials: "same-origin" });
    return response.ok ? await createImageBitmap(await response.blob()) : null;
  } catch {
    return null;
  }
}

/** A preset's document by its reference: built in, or from the server (the person's own or one shared with them). */
async function presetDocument(ref: PresetRef): Promise<{ doc: PresetDocument; name: string } | null> {
  if (ref.startsWith("builtin:")) {
    const doc = await loadBuiltin(ref.slice("builtin:".length));
    return doc ? { doc, name: doc.meta.name || ref } : null;
  }
  const detail = await vizApi.preset(ref);
  const checked = normalize(detail.document);
  return checked.doc ? { doc: checked.doc, name: detail.name } : null;
}

export function startDisplay(container: HTMLElement, first: DisplayInputs, hooks: DisplayHooks): DisplayRun {
  let inputs = first;
  const now = hooks.now ?? Date.now;
  const timers: Timers = hooks.link?.timers ?? browserTimers;
  const remote = createRemoteSource(hooks.perf ? { now: hooks.perf } : {});
  const stored = createStoredSource();
  const link = createDisplayLink({
    userId: inputs.userId,
    id: inputs.options.id,
    name: inputs.options.name,
    session: inputs.options.follow,
    streams: [...DISPLAY_STREAMS],
    ...hooks.link,
  });
  link.attach(remote);
  const hub = new AnalysisHub({ clock: link.clock, sources: [remote, stored] });
  hub.setOffset(inputs.options.sync_offset_ms);

  let stageStatus: StageStatus | null = null;
  let stopped = false;
  const safety = () => {
    const own = cleanSafety(inputs.settings.safety);
    return { ...own, motion: inputs.reducedMotion ? ("reduced" as const) : own.motion, brightness: Math.max(0.1, own.brightness * inputs.options.brightness) };
  };
  const stage = createStage(container, {
    hub,
    quality: inputs.options.profile,
    backend: inputs.options.backend === "automatic" ? "auto" : inputs.options.backend,
    safety: safety(),
    // Seen by others: the flash limiter stays on whatever the person chose for their own screens.
    shared: true,
    adaptive: true,
    env: hooks.env,
    onStatus(status) {
      stageStatus = status;
      emit();
    },
  });

  stage.setMedia({ image: presetImage });

  // --- what is drawn --------------------------------------------------------------------------------------------------

  let shownKey = "";
  let shown: { ref: PresetRef | null; name: string | null; note: string | null } = { ref: null, name: null, note: null };
  let base: PresetDocument | null = null;
  let loading = 0;

  function wanted(snap: ReceiverSnapshot): { ref: PresetRef | null; document: unknown; controls: Record<string, ParamValue> } {
    if (inputs.options.preset) return { ref: inputs.options.preset, document: null, controls: {} };
    const theirs = snap.preset;
    if (theirs && (isRef(theirs.ref) || theirs.document)) return { ref: isRef(theirs.ref) ? theirs.ref : null, document: theirs.ref ? null : theirs.document, controls: theirs.controls as Record<string, ParamValue> };
    return { ref: inputs.settings.start_preset ?? inputs.capabilities.default_preset ?? SAFE_FALLBACK, document: null, controls: {} };
  }

  async function choose(snap: ReceiverSnapshot): Promise<void> {
    const want = wanted(snap);
    const key = JSON.stringify([want.ref, want.ref ? null : want.document, want.controls]);
    if (key === shownKey) return;
    shownKey = key;
    const turn = ++loading;
    let note: string | null = null;
    let found: { doc: PresetDocument; name: string; ref: PresetRef | null } | null = null;
    try {
      if (want.ref) {
        const got = await presetDocument(want.ref);
        if (got) found = { ...got, ref: want.ref };
        else note = "That preset isn’t there any more, so this display shows another one.";
      } else {
        const checked = normalize(want.document);
        if (checked.doc) found = { doc: checked.doc, name: checked.doc.meta.name || "Unsaved preset", ref: null };
      }
    } catch {
      note = "The preset couldn’t be loaded, so this display shows another one.";
    }
    if (turn !== loading || stopped) return;
    if (found && Object.keys(want.controls).length) found = { ...found, doc: applyControls(found.doc, want.controls, CATALOG) };
    // Strong flashing never starts by itself on a screen others may see (decisions §8).
    if (found && (found.doc.accessibility.flashing === "strong" || accessibilityFloor(found.doc.scene, CATALOG).flashing === "strong")) {
      note = `${found.name} flashes strongly, which a display never shows by itself.`;
      found = null;
    }
    if (!found) {
      const fallback = await presetDocument(SAFE_FALLBACK).catch(() => null);
      if (turn !== loading || stopped || !fallback) return;
      found = { ...fallback, ref: SAFE_FALLBACK };
    }
    base = found.doc;
    shown = { ref: found.ref, name: found.name, note };
    applyPalette(snap);
    const result = await stage.show(dress(found.doc, wishesOf(inputs.settings)), { ref: found.ref ?? undefined, deliberate: inputs.options.preset !== null });
    if (turn !== loading || stopped) return;
    if (!result.shown && !result.superseded && result.error) shown = { ...shown, note: result.error.message };
    emit();
  }

  function applyPalette(snap: ReceiverSnapshot): void {
    if (!base) return;
    // The player's colors when it says which; else the person's own palette with the song's cover colors.
    const colors = snap.palette?.colors ?? [];
    if (colors.length >= 2 && !inputs.options.preset) stage.setPalette({ ...base.scene.palette, source: "custom", colors: colors.slice(0, 6), behavior: "fixed" });
    else stage.setPalette(personPalette(inputs.settings.palette, base.scene.palette));
  }

  // --- the song ---------------------------------------------------------------------------------------------------------

  let trackKey: string | null = null;
  let songAbort: AbortController | null = null;
  let storedTimer: unknown = null;
  let fonts: StageMedia["fonts"] | null = null;
  const fetchImage = hooks.fetchImage ?? decodedImage;

  function clearStoredTimer(): void {
    if (storedTimer !== null) timers.clearTimeout(storedTimer);
    storedTimer = null;
  }

  async function song(snap: ReceiverSnapshot): Promise<void> {
    const track = snap.state ? snap.track : null;
    const id = track?.id ?? null;
    const key = id ? `${snap.session?.session}:${id}` : null;
    if (key === trackKey) return;
    trackKey = key;
    songAbort?.abort();
    clearStoredTimer();
    const abort = new AbortController();
    songAbort = abort;
    if (!id || !track) {
      stored.setAnalysis(null, null);
      stage.setMedia({ track: null, artwork: null, artworkUrl: null, lyrics: null });
      return;
    }
    const artworkUrl = track.artwork_id ? `/api/v1/artwork/${encodeURIComponent(track.artwork_id)}?size=512` : null;
    const [artwork, colors, lyrics] = await Promise.all([
      artworkUrl ? fetchImage(artworkUrl, abort.signal).catch(() => null) : Promise.resolve(null),
      api.get<{ items: (CoverColors & { id: string })[] }>(`${VIZ_API}/palette`, { query: { track_id: [id] }, signal: abort.signal }).then((a) => a.items[0] ?? null, () => null),
      inputs.settings.lyrics.on || base?.scene.layers.some((l) => l.type === "lyrics") ? tracksApi.lyrics(id).catch(() => null as Lyrics | null) : Promise.resolve(null),
    ]);
    if (abort.signal.aborted || stopped) return;
    fonts ??= await (hooks.fonts ?? (() => stageFonts()))().catch(() => null);
    if (abort.signal.aborted || stopped) return;
    stage.setMedia({
      track: { id, title: track.title ?? "", artist: (track.artists ?? []).join(", "), album: track.album ?? null, durationS: snap.state?.duration ?? 0 },
      artwork,
      artworkUrl,
      lyrics: stageLyrics(lyrics, inputs.lyricsPrefs),
      ...(fonts ? { fonts } : {}),
    });
    stage.setPaletteInputs(paletteInputs({ track: { id }, colors, theme: safeTheme() }));
    if (inputs.capabilities.stored_analysis) storedTimer = timers.setTimeout(() => void storedAnalysis(id, abort.signal, 0), STORED_AFTER_MS);
  }

  /** The song's stored analysis, but only when no live frames came: the server makes one on first use. */
  async function storedAnalysis(id: string, signal: AbortSignal, tries: number): Promise<void> {
    storedTimer = null;
    if (signal.aborted || stopped) return;
    const status = hub.status();
    if (status.source === "remote" && status.basis === "measured") return;
    try {
      const answer = await api.get<unknown>(`${VIZ_API}/analysis`, { query: { track_id: id }, signal });
      if (signal.aborted || stopped) return;
      const parsed = parseStored(answer);
      if (parsed) {
        stored.setAnalysis(id, parsed);
        return;
      }
      const pending = answer as { state?: string; retry_after_ms?: number };
      if ((pending.state === "preparing" || pending.state === "waiting") && tries < STORED_TRIES) {
        const wait = Math.min(30_000, Math.max(2000, pending.retry_after_ms ?? 5000));
        storedTimer = timers.setTimeout(() => void storedAnalysis(id, signal, tries + 1), wait);
      }
    } catch (error) {
      if (signal.aborted) return;
      stored.setAnalysis(id, null, isApiError(error) ? error.message : null);
    }
  }

  // --- the view ---------------------------------------------------------------------------------------------------------

  let last: ReceiverSnapshot = link.snapshot();
  let viewKey = "";

  function picture(): PictureFacts {
    try {
      const s = hub.status();
      return { source: s.source, basis: s.basis, because: s.reason };
    } catch {
      return { source: null, basis: "none", because: null };
    }
  }

  function emit(): void {
    if (stopped) return;
    const facts = picture();
    const view: DisplayView = { snapshot: last, status: displayStatus(last, facts, now()), preset: shown, stage: stageStatus };
    const key = JSON.stringify([view.status, view.preset, stageStatus?.state, stageStatus?.backend, stageStatus?.reason, last]);
    if (key === viewKey) return;
    viewKey = key;
    try {
      link.showing({ preset_ref: shown.ref, basis: facts.basis });
    } catch {
      // only a status line on the Displays page
    }
    try {
      hooks.onView(view);
    } catch {
      // only the page
    }
  }

  const offChange = link.onChange((snap) => {
    last = snap;
    void choose(snap).catch(() => undefined);
    void song(snap).catch(() => undefined);
    applyPalette(snap);
    emit();
  });
  const offStatus = hub.onStatus(() => emit());
  const offCommand = link.onCommand((command) => {
    if (command.action === "preset") inputs = { ...inputs, options: { ...inputs.options, preset: isRef(command.ref) ? command.ref : null } };
    else if (command.action === "brightness") {
      inputs = { ...inputs, options: { ...inputs.options, brightness: command.value } };
      stage.setSafety(safety());
    } else if (command.action === "name") inputs = { ...inputs, options: { ...inputs.options, name: command.name } };
    else if (command.action === "follow") inputs = { ...inputs, options: { ...inputs.options, follow: command.session } };
    try {
      hooks.onCommand?.(command);
    } catch {
      // only the page
    }
    if (command.action === "preset") void choose(last).catch(() => undefined);
  });

  // Text and the clock keep out of the same pixels for hours (ambient shift), once a minute.
  let insetTimer: unknown = null;
  function shift(): void {
    if (insetTimer !== null) timers.clearTimeout(insetTimer);
    insetTimer = null;
    if (stopped) return;
    const none: Insets = { top: 0, right: 0, bottom: 0, left: 0 };
    stage.setMedia({ insets: inputs.options.ambient.shift ? ambientInsets(now(), none) : none });
    if (inputs.options.ambient.shift) insetTimer = timers.setTimeout(shift, 60_000);
  }
  shift();

  link.start();

  function safeTheme() {
    try {
      return themeColors();
    } catch {
      return null;
    }
  }

  return {
    link,
    stage,
    hub,
    update(next) {
      const before = inputs;
      inputs = { ...inputs, ...next, options: next.options ?? inputs.options };
      const o = inputs.options;
      const p = before.options;
      if (o.name !== p.name) link.setName(o.name);
      if (o.follow !== p.follow) link.follow(o.follow);
      if (o.profile !== p.profile) stage.setQuality(o.profile);
      if (o.backend !== p.backend) void stage.setBackend(o.backend === "automatic" ? "auto" : o.backend).catch(() => undefined);
      if (o.sync_offset_ms !== p.sync_offset_ms) hub.setOffset(o.sync_offset_ms);
      if (o.ambient.shift !== p.ambient.shift) shift();
      if (o.brightness !== p.brightness || inputs.settings.safety !== before.settings.safety || inputs.reducedMotion !== before.reducedMotion) stage.setSafety(safety());
      if (o.preset !== p.preset || inputs.settings !== before.settings) {
        shownKey = "";
        void choose(last).catch(() => undefined);
      }
      if (inputs.settings.palette !== before.settings.palette) applyPalette(last);
    },
    connectAgain() {
      link.start();
    },
    rest(resting) {
      if (resting) stage.pause();
      else stage.resume();
    },
    stop() {
      if (stopped) return;
      stopped = true;
      loading += 1;
      songAbort?.abort();
      clearStoredTimer();
      if (insetTimer !== null) timers.clearTimeout(insetTimer);
      offChange();
      offStatus();
      offCommand();
      link.stop();
      stage.dispose();
      hub.dispose();
    },
  };
}

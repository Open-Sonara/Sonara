/**
 * Sonara Visualizer (Phase 44), U5: the picture behind "Play as visuals" (a Rewind's cards over a moving picture). Loaded with
 * `import()` when somebody presses the button, never before. It draws with the page's one analysis (`pageHub`), so it moves to
 * whatever plays and slowly when nothing does; it never starts any sound. Each card gives the colors of the cover it is about.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { loadBuiltin } from "@/lib/visualizer/presets/index";
import { cleanSafety } from "@/lib/visualizer/render/safety";
import { createStage, type StageEnv, type StageStatus } from "@/lib/visualizer/render/stage";
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { accessibilityFloor } from "@/lib/visualizer/scene/floor";
import { normalize } from "@/lib/visualizer/scene/normalize";
import type { PresetDocument } from "@/lib/visualizer/scene/types";
import { VIZ_API, vizApi } from "./api";
import { pageHub } from "./hub";
import { type CoverColors, colorsOf } from "./palette";
import { RECAP_PRESET, type RecapScene, type SceneColors } from "./rewind";
import type { PresetRef, VizSafety } from "./types";

export interface RecapRun {
  /** The colors and cover of this card; the ones before stay while they load or when it has none. */
  scene(scene: Pick<RecapScene, "artwork" | "colors">): void;
  /** Null while it starts; the preset's name once it shows. */
  readonly shown: string | null;
  stop(): void;
}

export interface RecapOptions {
  /** The person's start preset, when one is set and may be shown; else `RECAP_PRESET`. */
  preset?: PresetRef | null;
  safety: Partial<VizSafety> | null | undefined;
  reducedMotion: boolean;
  onStatus?(status: StageStatus): void;
  env?: Partial<StageEnv>;
  /** Tests: what the colors are, instead of `GET /visualizer/palette`. */
  colorsOf?(query: SceneColors): Promise<string[]>;
}

async function documentOf(ref: PresetRef): Promise<PresetDocument | null> {
  if (ref.startsWith("builtin:")) return loadBuiltin(ref.slice("builtin:".length));
  const detail = await vizApi.preset(ref);
  return normalize(detail.document).doc ?? null;
}

async function storedColors(query: SceneColors): Promise<string[]> {
  const answer = await api.get<{ items: CoverColors[] }>(`${VIZ_API}/palette`, { query: query as Record<string, string> });
  return colorsOf(answer.items[0] ?? null);
}

async function artworkOf(url: string, signal: AbortSignal): Promise<ImageBitmap | null> {
  if (typeof createImageBitmap !== "function") return null;
  const response = await fetch(url, { credentials: "same-origin", signal });
  return response.ok ? createImageBitmap(await response.blob()) : null;
}

export async function startRecap(container: HTMLElement, options: RecapOptions): Promise<RecapRun> {
  const hub = await pageHub();
  const own = cleanSafety(options.safety ?? {});
  const stage = createStage(container, {
    hub,
    quality: "balanced",
    backend: "auto",
    adaptive: true,
    safety: { ...own, motion: options.reducedMotion ? "reduced" : own.motion },
    env: options.env,
    onStatus: options.onStatus,
  });
  let stopped = false;
  let shown: string | null = null;
  let doc: PresetDocument | null = null;
  // The person's own start preset, unless it flashes strongly; the calm one otherwise.
  for (const ref of [options.preset, RECAP_PRESET]) {
    if (!ref) continue;
    const found = await documentOf(ref).catch(() => null);
    if (stopped) break;
    if (!found || found.accessibility.flashing === "strong" || accessibilityFloor(found.scene, CATALOG).flashing === "strong") continue;
    doc = found;
    break;
  }
  if (doc && !stopped) {
    await stage.show(doc);
    shown = doc.meta.name;
  }

  let colorsKey = "";
  let artworkUrl: string | null = null;
  let abort: AbortController | null = null;
  let bitmap: ImageBitmap | null = null;

  return {
    get shown() {
      return shown;
    },
    scene(scene) {
      if (stopped) return;
      const key = scene.colors ? JSON.stringify(scene.colors) : "";
      if (key && key !== colorsKey && doc) {
        colorsKey = key;
        const palette = doc.scene.palette;
        void (options.colorsOf ?? storedColors)(scene.colors!).then(
          (colors) => {
            if (!stopped && colorsKey === key && colors.length >= 2) stage.setPalette({ ...palette, source: "custom", colors: colors.slice(0, 6), behavior: "fixed" });
          },
          () => undefined,
        );
      }
      if (scene.artwork && scene.artwork !== artworkUrl) {
        artworkUrl = scene.artwork;
        abort?.abort();
        const mine = new AbortController();
        abort = mine;
        void artworkOf(scene.artwork, mine.signal).then(
          (image) => {
            if (stopped || mine.signal.aborted) return image?.close();
            bitmap?.close();
            bitmap = image;
            stage.setMedia({ artwork: image, artworkUrl: scene.artwork });
          },
          () => undefined,
        );
      }
    },
    stop() {
      if (stopped) return;
      stopped = true;
      abort?.abort();
      stage.dispose();
      bitmap?.close();
      bitmap = null;
    },
  };
}

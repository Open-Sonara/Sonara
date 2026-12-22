"use client";

/**
 * Sonara Visualizer (Phase 44), editor: small pictures of layer types for the picker, drawn by the engine itself: one
 * short-lived stage on the sample signal at its drop draws each type with its defaults, takes a still and is disposed
 * when the picker closes. Kept for the session; until a picture is there the picker shows the group's icon.
 */
import { useEffect, useState } from "react";
import type { Stage } from "@/lib/visualizer/render/stage";
import { onlyLayer } from "@/lib/viz-app/editor/blank";
import { SampleClock } from "./use-stage";

const pictures = new Map<string, string>();
const failed = new Set<string>();

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** Whether a picture is one flat color: a layer that builds up over time (a history) hasn't drawn anything yet. */
async function flat(blob: Blob): Promise<boolean> {
  try {
    const bitmap = await createImageBitmap(blob);
    const canvas = new OffscreenCanvas(32, 18);
    const ctx = canvas.getContext("2d");
    if (!ctx) return false;
    ctx.drawImage(bitmap, 0, 0, 32, 18);
    bitmap.close();
    const data = ctx.getImageData(0, 0, 32, 18).data;
    let low = 255;
    let high = 0;
    for (let i = 0; i < data.length; i += 4) {
      const light = data[i] * 0.3 + data[i + 1] * 0.59 + data[i + 2] * 0.11;
      low = Math.min(low, light);
      high = Math.max(high, light);
    }
    return high - low < 8;
  } catch {
    return false;
  }
}

export function useLayerThumbnails(element: HTMLElement | null, open: boolean, types: readonly string[]): ReadonlyMap<string, string> {
  const [, setVersion] = useState(0);
  const key = types.join(",");

  useEffect(() => {
    const wanted = key.split(",").filter((t) => t && !pictures.has(t) && !failed.has(t));
    if (!open || !element || wanted.length === 0) return;
    let gone = false;
    let stage: Stage | null = null;
    let dispose: (() => void) | null = null;
    void (async () => {
      try {
        const engine = await import("@/lib/visualizer");
        const clock = new SampleClock();
        clock.seek(30);
        const hub = new engine.AnalysisHub({ clock, sources: [engine.createDemoSource()] });
        hub.force("demo");
        if (gone) return hub.dispose();
        stage = engine.createStage(element, { hub, quality: engine.suggestedProfile(engine.capabilities()), adaptive: false, safety: { ...engine.DEFAULT_SAFETY, flashing: "reduced", motion: "reduced" } });
        dispose = () => {
          stage?.dispose();
          hub.dispose();
        };
        for (const type of wanted) {
          if (gone) break;
          const doc = onlyLayer(type);
          if (!doc) {
            failed.add(type);
            continue;
          }
          const shown = await stage.show(doc, { ref: `thumb:${type}` });
          if (gone) break;
          if (!shown.shown || stage.status.lite) {
            failed.add(type);
            continue;
          }
          await wait(450);
          try {
            // A flat picture gets two more chances, a second and a half apart.
            for (let attempt = 0; attempt < 3 && !gone; attempt++) {
              const blob = await stage.capture({ width: 160, height: 90, without: ["artwork", "text", "video", "lyrics"] });
              if (attempt < 2 && (await flat(blob))) {
                await wait(1500);
                continue;
              }
              pictures.set(type, URL.createObjectURL(blob));
              setVersion((v) => v + 1);
              break;
            }
          } catch {
            failed.add(type);
          }
          if (gone) break;
        }
      } catch {
        // No pictures: the icons stay.
      } finally {
        if (!gone) {
          dispose?.();
          dispose = null;
        }
      }
    })();
    return () => {
      gone = true;
      dispose?.();
    };
  }, [element, open, key]);

  return pictures;
}

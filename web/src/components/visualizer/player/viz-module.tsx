"use client";

/**
 * Sonara Visualizer (Phase 44): a module's visualizer in the player's picture. The person chose it in the presets' "Module
 * visualizers"; the session holds that choice like a preset's and lets the stage rest, and the place the picture is drawn
 * in now shows the module's sandboxed frame instead (`ComponentFrame`, which feeds it the page's analysis when it asks
 * for `audio.analysis`, without the waveform unless the person lets apps have it).
 */
import { useMemo } from "react";
import { ComponentFrame } from "@/components/modules/component-frame";
import { type ComponentEntry, useComponents } from "@/components/modules/use-components";
import { useModuleExtensions } from "@/components/modules/use-extensions";
import { useVizPlayer, type VizModuleShown } from "@/lib/viz-app/player";

export interface VizModuleOnShow {
  shown: VizModuleShown;
  /** The component as this page has it, or null while that isn't known (or when it can't be shown here). */
  entry: ComponentEntry | null;
  title: string;
  moduleName: string;
  /** What it hears of the music, as far as this page knows: everything, the 64 bands, or nothing. */
  hears: "analysis" | "spectrum" | null;
}

/** What a module's component hears, by the capabilities it asked for. */
export function moduleHears(entry: ComponentEntry | null): "analysis" | "spectrum" | null {
  const caps = entry?.component.capabilities ?? [];
  if (caps.includes("audio.analysis")) return "analysis";
  if (caps.includes("audio.spectrum")) return "spectrum";
  return null;
}

/** The module visualizer on show instead of a preset, with its names; null while a preset shows. */
export function useVizModule(): VizModuleOnShow | null {
  const shown = useVizPlayer((s) => s.module);
  const entries = useComponents("visualizer");
  return useMemo(() => {
    if (!shown) return null;
    const entry = entries.find((e) => e.module.id === shown.moduleId && e.component.id === shown.componentId) ?? null;
    return { shown, entry, title: entry?.component.title ?? shown.title ?? "A module visualizer", moduleName: entry?.module.name ?? shown.moduleName ?? shown.moduleId, hears: moduleHears(entry) };
  }, [shown, entries]);
}

/** Over the stage, which rests meanwhile. Covers it fully: a frame that draws with gaps shows black there. */
export function VizModuleFrame({ module }: { module: VizModuleOnShow }) {
  const extensions = useModuleExtensions();
  return (
    <div className="absolute inset-0 bg-black" data-testid="viz-module-frame" data-module={module.shown.ref}>
      {module.entry ? (
        <ComponentFrame entry={module.entry} className="size-full" title={`${module.title}, a visualizer of ${module.moduleName}`} />
      ) : extensions.isError ? (
        <p className="absolute inset-x-4 bottom-4 rounded-md bg-black/70 px-3 py-2 text-sm text-white">The module visualizer can’t be loaded right now. The music isn’t affected.</p>
      ) : null}
    </div>
  );
}

"use client";

/**
 * Sonara Visualizer (Phase 44), editor: "Add a layer": every layer type of the catalog, by group, with a small picture the
 * engine draws of it. Types that can't be drawn here (WebGL only, on a browser without it) say so.
 */
import { AudioWaveform, Box, Brush, Clapperboard, Image as ImageIcon, Layers, Search, Shapes, Sparkles, SquareCode, Type, Waves } from "lucide-react";
import { useMemo, useState, type ComponentType } from "react";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { LAYERS } from "@/lib/visualizer/layers/index";
import type { LayerGroup, LayerSpec } from "@/lib/visualizer/scene/definitions";
import { useLayerThumbnails } from "./use-thumbnails";

export const GROUP_WORDS: Record<LayerGroup, string> = {
  background: "Backgrounds",
  spectrum: "Spectrum",
  waveform: "Waveform",
  particles: "Particles",
  geometry: "Shapes",
  shader: "Shaders and code",
  "3d": "3D",
  artwork: "Cover and pictures",
  text: "Text",
  video: "Video",
  other: "Other",
};
const GROUP_ICONS: Record<LayerGroup, ComponentType<{ className?: string }>> = {
  background: Brush,
  spectrum: AudioWaveform,
  waveform: Waves,
  particles: Sparkles,
  geometry: Shapes,
  shader: SquareCode,
  "3d": Box,
  artwork: ImageIcon,
  text: Type,
  video: Clapperboard,
  other: Layers,
};
const ORDER: LayerGroup[] = ["background", "spectrum", "waveform", "particles", "geometry", "shader", "3d", "artwork", "text", "video", "other"];

export function groupsOf(specs: readonly LayerSpec[], query = ""): { group: LayerGroup; specs: LayerSpec[] }[] {
  const q = query.trim().toLowerCase();
  const shown = q ? specs.filter((s) => `${s.label} ${s.help} ${GROUP_WORDS[s.group] ?? ""}`.toLowerCase().includes(q)) : specs;
  const groups = new Map<LayerGroup, LayerSpec[]>();
  for (const spec of shown) {
    const group = ORDER.includes(spec.group) ? spec.group : "other";
    groups.set(group, [...(groups.get(group) ?? []), spec]);
  }
  return ORDER.filter((g) => groups.has(g)).map((group) => ({ group, specs: groups.get(group)! }));
}

export interface LayerPickerProps {
  open: boolean;
  onOpenChange(open: boolean): void;
  onPick(type: string): void;
  /** The preset is full (16 layers). */
  full: boolean;
  /** WebGL 2 can draw here. */
  webgl: boolean;
}

export function LayerPicker({ open, onOpenChange, onPick, full, webgl }: LayerPickerProps) {
  const [query, setQuery] = useState("");
  // A state, not a ref: the dialog's content mounts a moment after it opens.
  const [host, setHost] = useState<HTMLDivElement | null>(null);
  const specs = useMemo(() => LAYERS.map((l) => l.spec), []);
  const groups = useMemo(() => groupsOf(specs, query), [specs, query]);
  const pictures = useLayerThumbnails(host, open, useMemo(() => specs.filter((s) => s.group !== "video" && s.group !== "text").map((s) => s.type), [specs]));
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] max-w-3xl grid-rows-[auto_auto_minmax(0,1fr)] sm:max-w-3xl" data-testid="viz-layer-picker">
        <DialogHeader>
          <DialogTitle>Add a layer</DialogTitle>
          <DialogDescription>{full ? "The preset has as many layers as it can hold (16). Delete one to add another." : "It goes on top; you can move it down afterwards."}</DialogDescription>
        </DialogHeader>
        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Find a layer" aria-label="Find a layer" className="pl-8" />
        </div>
        <div className="min-h-0 overflow-y-auto pr-1">
          {groups.length === 0 && <p className="py-6 text-center text-sm text-muted-foreground">No layer has that in its name.</p>}
          {groups.map(({ group, specs: list }) => {
            const Icon = GROUP_ICONS[group];
            return (
              <section key={group} className="mb-5" aria-labelledby={`viz-group-${group}`}>
                <h3 id={`viz-group-${group}`} className="mb-2 text-xs font-medium tracking-wide text-muted-foreground uppercase">
                  {GROUP_WORDS[group]}
                </h3>
                <ul className="grid grid-cols-2 gap-2 sm:grid-cols-3 md:grid-cols-4">
                  {list.map((spec) => {
                    const drawable = webgl || spec.backends.includes("canvas2d");
                    const picture = pictures.get(spec.type);
                    return (
                      <li key={spec.type}>
                        <button
                          type="button"
                          disabled={full}
                          onClick={() => onPick(spec.type)}
                          data-testid={`viz-add-${spec.type}`}
                          className="grid w-full gap-1.5 rounded-lg border border-border p-1.5 text-left outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <span className="flex aspect-video items-center justify-center overflow-hidden rounded-md bg-black">
                            {/* eslint-disable-next-line @next/next/no-img-element -- a still the engine drew here, as an object URL */}
                            {picture ? <img src={picture} alt="" className="size-full object-cover" /> : <Icon className="size-6 text-white/60" aria-hidden />}
                          </span>
                          <span className="px-0.5 text-sm font-medium">
                            {spec.label}
                          </span>
                          <span className="line-clamp-2 px-0.5 text-xs text-muted-foreground">
                            {spec.help}
                            {!drawable && " Needs WebGL 2, which this browser doesn't offer."}
                          </span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </section>
            );
          })}
        </div>
        <div ref={setHost} aria-hidden className="pointer-events-none absolute bottom-0 left-0 h-[90px] w-[160px] opacity-0" />
      </DialogContent>
    </Dialog>
  );
}

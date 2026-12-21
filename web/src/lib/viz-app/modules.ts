/**
 * Sonara Visualizer (Phase 44): what modules add to it (docs/API.md, "Presets, files and visualizers of modules").
 *
 * - **Presets** a module brings along are in every list of presets (`origin: "module"`): nothing to do here.
 * - **Importers** turn a file of another program into a preset. The answer is a complete document that Sonara has checked;
 *   show it like any import, then save it with `POST /visualizer/presets/import`.
 * - **Module visualizers** draw by themselves in their sandboxed frame instead of a preset. To show one, take the entry with the
 *   same `module_id` and `component_id` from `useComponents("visualizer")` (it respects "Custom components from modules" in the
 *   person's settings) and give it to `<ComponentFrame entry={entry} className="size-full" />`.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ComponentCapability } from "@/lib/api/types";
import { VIZ_API } from "./api";
import type { PresetDocument } from "./document";
import { vizKeys } from "./keys";
import type { PresetNote, PresetRequirements, VizPreset } from "./types";

export interface VizImporter {
  module_id: string;
  module_name: string;
  key: string;
  label: string;
  description: string | null;
  /** Endings of the files it reads, lower case with the dot (`.milk`). */
  suffixes: string[];
  /** False: the module didn't answer the last health check, so it may not answer now. */
  healthy: boolean;
}

export interface VizModuleStage {
  /** `<module id>:<component id>`, as in a theme's `now_playing.visualizer`. */
  ref: string;
  module_id: string;
  module_name: string;
  component_id: string;
  title: string;
  description: string | null;
  /** `analysis`: everything the Visualizer hears; `spectrum`: 64 bands; null: it draws without the sound. */
  hears: "analysis" | "spectrum" | null;
  url: string;
  capabilities: ComponentCapability[];
}

export interface VizModules {
  importers: VizImporter[];
  visualizers: VizModuleStage[];
}

/** What a module made of a file. Nothing is saved yet. */
export interface VizModuleImport {
  module_id: string;
  module_name: string;
  document: PresetDocument;
  name: string;
  category: string;
  flashing: VizPreset["flashing"];
  motion: VizPreset["motion"];
  requirements: PresetRequirements;
  /** What Sonara changed about it. */
  notes: PresetNote[];
  /** What the module says it couldn't take over. */
  said: string[];
}

/** Bytes of a file's text (`limits` of the server's importers). */
export const MAX_IMPORT_BYTES = 512 * 1024;

export const vizModuleKeys = { all: [...vizKeys.all, "modules"] as const };

export const vizModulesApi = {
  list: () => api.get<VizModules>(`${VIZ_API}/modules`),
  /** The module gets the file's name and text, nothing about the person. Takes up to 30 seconds. */
  read: (importer: Pick<VizImporter, "module_id" | "key">, file: { name: string; text: string }, signal?: AbortSignal) =>
    api.post<VizModuleImport>(`${VIZ_API}/modules/${encodeURIComponent(importer.module_id)}/${encodeURIComponent(importer.key)}/import`, file, { signal }),
};

/** The importers that read a file of this name. More than one: let the person choose. */
export function importersFor(fileName: string, importers: readonly VizImporter[]): VizImporter[] {
  const name = fileName.toLowerCase();
  return importers.filter((importer) => importer.suffixes.some((suffix) => name.endsWith(suffix)));
}

/** For `<input type="file" accept>`: Sonara's own files, then what modules read. */
export function importAccept(own: readonly string[], importers: readonly VizImporter[]): string {
  return [...new Set([...own, ...importers.flatMap((importer) => importer.suffixes)])].join(",");
}

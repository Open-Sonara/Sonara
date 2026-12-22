/**
 * Sonara Visualizer (Phase 44) for Sonara Flow's editor: what the pickers `visualizer_preset`, `visualizer_collection` and
 * `visualizer_light` list. Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { VIZ_API, vizApi } from "./api";
import { vizKeys } from "./keys";
import type { VizPreset } from "./types";

const PAGE = 100;
const MAX_PAGES = 6;

/** Something with a name to choose. */
export interface VizChoice {
  id: UUID;
  name: string;
}

async function presets(signal?: AbortSignal): Promise<VizPreset[]> {
  const found: VizPreset[] = [];
  let cursor: string | undefined;
  for (let page = 0; page < MAX_PAGES; page++) {
    const answer = await vizApi.presets({ limit: PAGE, cursor }, signal);
    found.push(...answer.items);
    if (!answer.next_cursor) break;
    cursor = answer.next_cursor;
  }
  return found;
}

export const vizPickerApi = {
  presets,
  collections: () => api.get<{ items: VizChoice[] }>(`${VIZ_API}/collections`, { query: { limit: PAGE } }),
  /** `GET /visualizer/lights` answers with the lights this person may use under `lights` (and refuses while they're off). */
  lights: async (): Promise<{ items: VizChoice[] }> => {
    const answer = await api.get<{ lights?: VizChoice[] }>(`${VIZ_API}/lights`);
    return { items: (answer.lights ?? []).map(({ id, name }) => ({ id, name })) };
  },
};

export const vizPickerKeys = {
  presets: [...vizKeys.presets, "flow"] as const,
  collections: [...vizKeys.collections, "flow"] as const,
  lights: [...vizKeys.lights, "flow"] as const,
};

/** What to know before choosing a preset for a workflow: strong flashing only starts where a device allows it. */
export function presetHint(preset: Pick<VizPreset, "flashing" | "shared_by">): string | undefined {
  if (preset.flashing === "strong") return "strong flashing";
  return preset.shared_by ? `by ${preset.shared_by}` : undefined;
}

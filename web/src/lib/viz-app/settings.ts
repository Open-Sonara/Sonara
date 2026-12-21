/**
 * Sonara Visualizer (Phase 44): what the server's settings page offers: the `visualizer` settings group (`GET/PUT
 * /settings/visualizer`, which also works while the Visualizer is off) in groups with words for every field. The server
 * checks the same ranges. A setting whose part isn't built (`needs`) isn't offered: it would do nothing anyone can see.
 * Your own settings are U1's (`/visualizer/settings`).
 * Not desktop-synced; no `next/*` imports.
 */
import type { VisualizerServerSettings } from "@/lib/api/types";
import type { FieldErrors } from "@/lib/utils/validation";
import type { VizBuiltKey } from "./nav";

type KeysOf<T, V> = { [K in keyof T]: T[K] extends V ? K : never }[keyof T] & string;

interface Words {
  label: string;
  hint: string;
  /** Any of these has to be built. */
  needs?: readonly VizBuiltKey[];
}
export interface NumberSetting extends Words {
  type: "number";
  key: KeysOf<VisualizerServerSettings, number>;
  min: number;
  max: number;
  unit?: string;
  /** Only matters while this switch is on. */
  with?: KeysOf<VisualizerServerSettings, boolean>;
}
export interface SwitchSetting extends Words {
  type: "switch";
  key: Exclude<KeysOf<VisualizerServerSettings, boolean>, "enabled">;
}
export type ServerSetting = NumberSetting | SwitchSetting;

export interface ServerGroup {
  id: string;
  title: string;
  description: string;
  settings: readonly ServerSetting[];
}

export const SERVER_GROUPS: readonly ServerGroup[] = [
  {
    id: "limits",
    title: "Per person",
    description: "How much one person may keep. What is there already stays when you lower it.",
    settings: [
      { type: "number", key: "max_presets", label: "Presets", hint: "Their own, not the ones that come with Sonara.", min: 1, max: 10_000 },
      { type: "number", key: "max_images", label: "Pictures", hint: "For use in presets. 0: nobody can add any.", min: 0, max: 5000, needs: ["editor"] },
    ],
  },
  {
    id: "analysis",
    title: "Prepared analysis",
    description: "Where a browser can’t listen to the music itself (on an iPhone, for another device, for a display), the picture can follow an analysis made by the server.",
    settings: [
      { type: "switch", key: "stored_analysis", label: "Prepare songs when asked", hint: "The server reads a song once when somebody needs it. It uses the processor for a few seconds a song.", needs: ["player", "timelines"] },
      { type: "number", key: "stored_analysis_cache_mb", label: "Space for it", hint: "The songs used longest ago go first. They can be made again.", min: 16, max: 10_240, unit: "MB", with: "stored_analysis", needs: ["player", "timelines"] },
    ],
  },
  {
    id: "screens",
    title: "Other screens and programs",
    description: "Everyone decides for themselves whether their own music may be followed.",
    settings: [
      { type: "switch", key: "displays", label: "Displays", hint: "People can open the visualizer on another screen, following what plays on one of their devices.", needs: ["displays"] },
      { type: "switch", key: "overlays", label: "Overlays", hint: "People can make a page for OBS and other streaming software. Off: those that exist show nothing.", needs: ["displays"] },
      { type: "switch", key: "external_streams", label: "Programs with an API key", hint: "Programs and modules with the scope “Read the visualizer” can follow the levels and beats of the person they belong to, never the music itself.", needs: ["displays"] },
      { type: "number", key: "max_hz", label: "Updates a second", hint: "For each display, overlay and program, at most.", min: 1, max: 30, needs: ["displays"] },
    ],
  },
  {
    id: "lights",
    title: "Lights",
    description: "Lamps and LED strips in your network that follow the music.",
    settings: [{ type: "switch", key: "lights_enabled", label: "Use lights", hint: "Off: the lights you added stay in the list, and nothing is sent to them.", needs: ["lights"] }],
  },
  {
    id: "usage",
    title: "Statistics",
    description: "Only for the person they are about.",
    settings: [{ type: "switch", key: "usage_statistics", label: "People may count which presets they use", hint: "Everyone switches it on for themselves; it’s off until they do.", needs: ["settings"] }],
  },
];

/** The groups with something to set on this build. */
export function offeredGroups(built: (key: VizBuiltKey) => boolean, groups: readonly ServerGroup[] = SERVER_GROUPS): ServerGroup[] {
  return groups.map((g) => ({ ...g, settings: g.settings.filter((s) => !s.needs || s.needs.some((key) => built(key))) })).filter((g) => g.settings.length > 0);
}

/** Problems by field, before asking the server. */
export function serverProblems(value: VisualizerServerSettings, groups: readonly ServerGroup[] = SERVER_GROUPS): FieldErrors {
  const out: FieldErrors = {};
  for (const setting of groups.flatMap((g) => g.settings)) {
    if (setting.type !== "number") continue;
    const found = value[setting.key];
    if (!Number.isInteger(found) || found < setting.min || found > setting.max) {
      out[setting.key] = `Enter a whole number from ${setting.min.toLocaleString("en-US")} to ${setting.max.toLocaleString("en-US")}.`;
    }
  }
  return out;
}

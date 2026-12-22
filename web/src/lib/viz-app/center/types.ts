/**
 * Sonara Visualizer (Phase 44), U2: the shapes of the center's routes (docs/API.md "Visualizer": files and copies of
 * presets, pictures, collections, rules, what shows now, installed presets and collections; `GET /registry`).
 * Not desktop-synced; no `next/*` imports.
 */
import type { DirectoryEntry, UUID } from "@/lib/api/types";
import type { PresetDocument } from "../document";
import type { Flashing, Motion, PresetNote, PresetRef, PresetRequirements, VizPreset, VizPresetDetail } from "../types";

// --- presets ----------------------------------------------------------------------------------------------------------------

/** A preset's `package` as the server gives it now: `update` from the registry's last look, only for one's own. */
export interface PresetPackage {
  id: string;
  version: string | null;
  update?: string | null;
  /** Updated together with the collection it came with. */
  part_of_collection?: boolean;
}

/** What changed on an installed preset or collection, or what an update brings, in words. */
export interface PackageChange {
  path: string;
  code: "added" | "removed" | "changed" | "moved" | "lost" | (string & {});
  label: string;
}

/** `GET /presets/{ref}` with what S1 added: the person's changes on an installed one, in words. */
export type PresetDetail = Omit<VizPresetDetail, "package"> & { package: PresetPackage | null; changes?: PackageChange[] };

/** The preset of a list, with the package as it is now. */
export type GalleryPreset = Omit<VizPreset, "package"> & { package: PresetPackage | null };

/** `POST /presets/check`: what a file is, worked out from it. Nothing is kept. */
export interface PresetCheck {
  name: string;
  description: string;
  author: string;
  license: string;
  category: string;
  tags: string[];
  flashing: Flashing;
  motion: Motion;
  requirements: PresetRequirements;
  notes: PresetNote[];
}

export type SourceFormat = "milkdrop" | "butterchurn" | "shadertoy" | "isf";

export interface PresetImport {
  document: PresetDocument;
  name?: string;
  source_format?: SourceFormat;
  source_text?: string;
}

/** `POST /presets/{ref}/update` (also with `dry_run`). */
export interface PresetUpdate {
  preset: PresetDetail;
  previous_version: string | null;
  version: string;
  changes: PackageChange[];
  lost: PackageChange[];
  dry_run: boolean;
}

/** `POST /images`. */
export interface VizImage {
  id: UUID;
  /** What a document names it: `asset:<id>`. */
  asset: string;
  kind: "texture" | "preview";
  url: string;
  width: number;
  height: number;
  bytes: number;
  used: boolean;
  created_at: string;
}

// --- collections ------------------------------------------------------------------------------------------------------------

export type CollectionOrder = "sequential" | "random" | "weighted";
export type CollectionSwitchOn = "track" | "time" | "beat" | "quiet";
export const DEVICE_TYPES = ["browser", "desktop", "mobile", "tablet", "tv", "speaker", "other"] as const;
export type DeviceType = (typeof DEVICE_TYPES)[number];

export interface CollectionItem {
  ref: PresetRef;
  /** 1–10; counts with `order: "weighted"`. */
  weight: number;
}

export interface CollectionConfig {
  items: CollectionItem[];
  order: CollectionOrder;
  switch: { on: CollectionSwitchOn; seconds: number; beats: number };
  /** Null: each preset's own. */
  transition: { type: string; duration: number } | null;
  /** The person's own devices. */
  devices: UUID[];
  device_types: DeviceType[];
  /** Theme ids, or `default` for Sonara's own look. */
  themes: string[];
}

/** A preset as a collection or a rule shows it. */
export interface PresetBrief {
  ref: PresetRef;
  name: string;
  category: string;
  flashing: Flashing;
  motion: Motion;
  preview_url: string | null;
}

export interface VizCollection {
  id: UUID;
  name: string;
  description: string;
  origin: "own" | "copy" | "import" | "template" | (string & {});
  mine: boolean;
  shared_by: string | null;
  visibility: "private" | "server";
  /** It plays when nothing else was chosen. */
  rotation: boolean;
  /** Counts what is gone too. */
  count: number;
  order: CollectionOrder;
  switch: CollectionConfig["switch"];
  previews: PresetBrief[];
  devices: UUID[];
  device_types: DeviceType[];
  themes: string[];
  package: PresetPackage | null;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface VizCollectionDetail extends VizCollection {
  config: CollectionConfig;
  /** What this person can see, by ref. */
  presets: Record<PresetRef, PresetBrief>;
  /** Refs of what is gone or no longer shared. */
  missing: PresetRef[];
  /** Private presets in a shared collection of one's own. */
  hidden_from_others: PresetRef[];
  changes: PackageChange[];
}

export interface CollectionPage {
  items: VizCollection[];
  next_cursor: string | null;
}

export interface CollectionChanges {
  version: number;
  name?: string;
  description?: string;
  config?: Partial<CollectionConfig> & { items: CollectionItem[] };
  visibility?: "private" | "server";
  rotation?: boolean;
}

export interface CollectionSaved {
  collection: VizCollectionDetail;
  notes: PresetNote[];
}

// --- rules ------------------------------------------------------------------------------------------------------------------

export type RuleFieldKind = "things" | "choices" | "number" | "yes_no" | "time";
export type RuleOp = "is" | "is_not" | "at_least" | "at_most" | "between";

export interface RuleField {
  field: string;
  label: string;
  help: string;
  kind: RuleFieldKind;
  ops: RuleOp[];
  /** It's about what plays: while nothing plays it doesn't fit. */
  needs_song: boolean;
  /** For `things`: what the ids are of. */
  of: string | null;
  unit: string | null;
  min: number | null;
  max: number | null;
  choices: { value: string; label: string }[] | null;
}

export interface RuleLimits {
  rules: number;
  conditions: number;
  depth: number;
  values: number;
}

export interface RuleFields {
  fields: RuleField[];
  limits: RuleLimits;
}

export type RuleValue = string[] | number | [number, number] | boolean | [string, string];

export interface RuleCondition {
  field: string;
  op: RuleOp;
  value: RuleValue;
}

export type RuleGroup = { all: RuleNode[] } | { any: RuleNode[] };
export type RuleNode = RuleCondition | RuleGroup;

export type PaletteSourceName = "preset" | "artwork" | "playlist" | "theme" | "custom" | "genre" | "time" | "procedural";

export interface RuleAction {
  preset?: PresetRef | null;
  collection?: UUID | null;
  palette?: PaletteSourceName | null;
  colors?: string[];
  intensity?: number | null;
  brightness?: number | null;
  mode?: "video" | "ambient" | null;
}

export interface VizRule {
  id: UUID;
  name: string;
  enabled: boolean;
  position: number;
  conditions: RuleGroup;
  action: RuleAction;
  /** Sentences to show as they are. */
  when: string;
  then: string;
  /** Names of the ids in it; an id without a name is gone. */
  names: Record<string, string>;
  preset: PresetBrief | null;
  collection: { id: UUID; name: string } | null;
  problem: "missing" | "category" | "unreadable" | null;
  created_at: string;
  updated_at: string;
}

export interface RuleIn {
  conditions: RuleGroup;
  action: RuleAction;
  name?: string;
  enabled?: boolean;
  first?: boolean;
}

/** A moment to ask about (`POST /pick`, `POST /rules/test`); all of it can be left out. */
export interface PickMoment {
  track_id?: UUID;
  context?: { type: string; id: string };
  device_id?: UUID;
  device_type?: DeviceType;
  theme?: string;
  screen?: ("small" | "tv" | "vertical")[];
  timezone?: string;
  time?: string;
  weekday?: string;
}

export interface RuleTestItem {
  id: UUID | null;
  name: string;
  enabled: boolean;
  fits: boolean;
  wins: boolean;
  skipped: string | null;
  conditions: { says: string; fits: boolean; known: string | null }[];
}

export interface PickAnswer {
  preset: PresetBrief | null;
  collection: { id: UUID; name: string; version: number } | null;
  /** `blend`: the look the Blend it's played from shares. */
  by: "rule" | "blend" | "placed" | "rotation" | "device" | "start" | "theme" | "last" | "default" | (string & {});
  reason: string;
  rule: { id: UUID; name: string } | null;
  palette: { source: string; colors: string[] } | null;
  palette_from: "rule" | "blend" | "theme" | null;
  intensity: number | null;
  brightness: number | null;
  mode: "video" | "ambient" | null;
  transition: { type: string; duration: number } | null;
  skipped: { by: string; reason: "missing" | "category" | "strong" | "empty" | (string & {}); name: string | null; ref: string | null; rule_id: UUID | null }[];
}

// --- packages and the registry ----------------------------------------------------------------------------------------------

export type VizTemplateKind = "visualizer_preset" | "visualizer_collection";

/** What the directory says about a template of the Visualizer (can be null). */
export interface RegistryVizFacts {
  category: string | null;
  flashing: Flashing | null;
  motion: Motion | null;
  backends: string[] | null;
  presets: number | string[] | null;
}

/** A template of `GET /registry` with what S1 added for the Visualizer. */
export interface VizRegistryTemplate extends Omit<DirectoryEntry, "directory"> {
  directory: string;
  kind: string;
  tags?: string[];
  visualizer?: RegistryVizFacts | null;
}

/** `visualizer` of `GET /registry/templates/{id}`: worked out from the file itself. */
export interface TemplateVizFacts {
  flashing: Flashing;
  motion: Motion;
  requirements: PresetRequirements;
  /** Names of the presets in it. */
  presets: string[];
  /** Built-in presets a collection names. */
  builtin: string[];
  device_types: DeviceType[];
  notes: PresetNote[];
}

/** `GET /visualizer/packages`. */
export interface InstalledPackage {
  package: string;
  version: string;
  update: string | null;
  kind: VizTemplateKind | (string & {});
  name: string;
  ids: { preset_ref?: PresetRef; collection_id?: UUID };
  /** The person changed something on it. */
  changed: boolean;
}

/** `POST /packages/check`. */
export interface PackageCheck {
  id: string;
  kind: VizTemplateKind | (string & {});
  name: string;
  version: string;
  author: string;
  license: string;
  description: string;
  tags: string[];
  facts: Partial<TemplateVizFacts> | null;
  installed_version: string | null;
}

/** `POST /packages/install`, `POST /registry/templates/{id}/apply`. */
export interface PackageInstalled {
  id?: string;
  version?: string;
  kind: string;
  name: string;
  preset_ref?: PresetRef | null;
  collection_id?: UUID | null;
  presets?: number;
  lost: (string | PackageChange)[];
  notes?: PresetNote[];
}

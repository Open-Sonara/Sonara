/**
 * Sonara Visualizer (Phase 44), U2: rules without React. "When <conditions> → <what shows>": the fields a condition can ask
 * come from the server (`GET /rules/fields`), never from a list here; this file only knows the five kinds of values. Also
 * the ready-made examples, made from the fields, the library's genres and the presets there are.
 * Not desktop-synced; no `next/*` imports.
 */
import type { Flashing, Motion, PresetRef } from "../types";
import type { GalleryPreset, PaletteSourceName, RuleAction, RuleCondition, RuleField, RuleGroup, RuleIn, RuleLimits, RuleNode, RuleOp } from "./types";

export const isGroup = (node: RuleNode): node is RuleGroup => "all" in node || "any" in node;
export const groupMode = (group: RuleGroup): "all" | "any" => ("any" in group ? "any" : "all");
export const groupItems = (group: RuleGroup): RuleNode[] => ("any" in group ? group.any : group.all);
export const makeGroup = (mode: "all" | "any", items: RuleNode[]): RuleGroup => (mode === "any" ? { any: items } : { all: items });

export const OP_WORDS: Record<RuleOp, string> = { is: "is", is_not: "is not", at_least: "is at least", at_most: "is at most", between: "is between" };

/** A new condition about a field, with a value that can be saved as it is where there is one. */
export function newCondition(field: RuleField): RuleCondition {
  const op = field.ops[0] ?? "is";
  switch (field.kind) {
    case "things":
    case "choices":
      return { field: field.field, op, value: [] };
    case "yes_no":
      return { field: field.field, op: "is", value: true };
    case "time":
      return { field: field.field, op: "between", value: ["22:00", "06:00"] };
    case "number": {
      const min = field.min ?? 0;
      const max = field.max ?? 100;
      const middle = max <= 1 ? 0.5 : field.field === "bpm" ? 120 : field.field === "year" ? 2000 : Math.round((min + max) / 2);
      return { field: field.field, op, value: op === "between" ? [middle, Math.min(max, middle + (max <= 1 ? 0.25 : 20))] : middle };
    }
  }
}

/** The value a condition keeps when its operator changes (one number ↔ two). */
export function withOp(condition: RuleCondition, op: RuleOp, field: RuleField | undefined): RuleCondition {
  if (field?.kind !== "number") return { ...condition, op };
  const value = condition.value;
  if (op === "between") {
    const low = typeof value === "number" ? value : Array.isArray(value) ? Number(value[0]) : (field.min ?? 0);
    const high = Math.min(field.max ?? low, low + ((field.max ?? 1) <= 1 ? 0.25 : 20));
    return { ...condition, op, value: [low, high] };
  }
  return { ...condition, op, value: Array.isArray(value) ? Number(value[0]) : value };
}

export function countNodes(group: RuleGroup): number {
  return groupItems(group).reduce((n, node) => n + 1 + (isGroup(node) ? countNodes(node) : 0), 0);
}

const TIME = /^([01]\d|2[0-3]):[0-5]\d$/;

/** What keeps a condition from being saved, in words; null when it can be. */
export function conditionProblem(condition: RuleCondition, field: RuleField | undefined, limits: RuleLimits): string | null {
  if (!field) return "Sonara doesn’t know this any more: take it out.";
  const value = condition.value;
  switch (field.kind) {
    case "things":
    case "choices": {
      const list = Array.isArray(value) ? value : [];
      if (!list.length) return field.kind === "things" ? `Choose at least one: ${field.label.toLowerCase()}.` : "Choose at least one.";
      return list.length > limits.values ? `At most ${limits.values}.` : null;
    }
    case "number": {
      const numbers = Array.isArray(value) ? value.map(Number) : [Number(value)];
      if (numbers.some((n) => !Number.isFinite(n))) return "Give a number.";
      if (numbers.some((n) => (field.min !== null && n < field.min) || (field.max !== null && n > field.max))) return `Between ${field.min} and ${field.max}.`;
      return numbers.length === 2 && numbers[0] > numbers[1] ? "The first number is the smaller one." : null;
    }
    case "time":
      return Array.isArray(value) && value.length === 2 && value.every((v) => typeof v === "string" && TIME.test(v)) ? null : "Give two times, like 22:00 and 06:00.";
    case "yes_no":
      return typeof value === "boolean" ? null : "Choose yes or no.";
  }
}

/** The first problem of a whole rule, or null. */
export function ruleProblem(rule: Pick<RuleIn, "conditions" | "action">, fields: readonly RuleField[], limits: RuleLimits): string | null {
  if (countNodes(rule.conditions) > limits.conditions) return `At most ${limits.conditions} conditions in a rule.`;
  const walk = (group: RuleGroup, depth: number): string | null => {
    if (depth > limits.depth) return `Groups go at most ${limits.depth} deep.`;
    for (const node of groupItems(group)) {
      const problem = isGroup(node) ? (groupItems(node).length ? walk(node, depth + 1) : "A group is empty: add a condition or take it out.") : conditionProblem(node, fields.find((f) => f.field === node.field), limits);
      if (problem) return problem;
    }
    return null;
  };
  return walk(rule.conditions, 1) ?? actionProblem(rule.action);
}

export function actionProblem(action: RuleAction): string | null {
  const changes = Boolean(action.preset || action.collection || action.palette || action.intensity != null || action.brightness != null || action.mode);
  if (!changes) return "Say what it changes: a preset, a collection, the colors, the strength or the brightness.";
  if (action.palette === "custom" && !((action.colors?.length ?? 0) >= 2 && (action.colors?.length ?? 0) <= 6)) return "Your own colors need 2 to 6 colors.";
  return null;
}

/** What a rule sends: empty parts left out. */
export function cleanAction(action: RuleAction): RuleAction {
  const out: RuleAction = {};
  if (action.preset) out.preset = action.preset;
  else if (action.collection) out.collection = action.collection;
  if (action.palette) out.palette = action.palette;
  if (action.palette === "custom") out.colors = (action.colors ?? []).slice(0, 6);
  if (action.intensity != null) out.intensity = Math.round(action.intensity * 100) / 100;
  if (action.brightness != null) out.brightness = Math.round(action.brightness * 100) / 100;
  if (action.mode) out.mode = action.mode;
  return out;
}

export const PALETTES: readonly PaletteSourceName[] = ["preset", "artwork", "playlist", "theme", "genre", "time", "procedural", "custom"];
export const PALETTE_WORDS: Record<PaletteSourceName, string> = {
  preset: "The preset’s own colors",
  artwork: "Colors of the cover",
  playlist: "Colors of the playlist’s picture",
  theme: "Colors of the theme",
  genre: "Colors that suit the genre",
  time: "Colors of the time of day",
  procedural: "Colors that change by themselves",
  custom: "Your own colors",
};

// --- ready-made examples ----------------------------------------------------------------------------------------------------

export interface RuleExample {
  key: string;
  title: string;
  description: string;
  rule: RuleIn;
  /** Something the person has to choose before it can be saved. */
  missing: string | null;
}

const MOTIONS: readonly Motion[] = ["still", "low", "medium", "high"];
const FLASHINGS: readonly Flashing[] = ["none", "mild", "strong"];

/** The liveliest or calmest preset that doesn't flash much, from those there are. */
function presetBy(presets: readonly GalleryPreset[], want: "lively" | "calm"): PresetRef | null {
  const fine = presets.filter((p) => FLASHINGS.indexOf(p.flashing) <= 1 && !p.requirements.groups?.includes("video") && !p.requirements.groups?.includes("text"));
  const sorted = [...fine].sort((a, b) => {
    const m = MOTIONS.indexOf(a.motion) - MOTIONS.indexOf(b.motion);
    return (want === "calm" ? m : -m) || FLASHINGS.indexOf(a.flashing) - FLASHINGS.indexOf(b.flashing);
  });
  const best = sorted[0];
  if (!best) return null;
  if (want === "calm" && MOTIONS.indexOf(best.motion) > 1) return null;
  if (want === "lively" && MOTIONS.indexOf(best.motion) < 2) return null;
  return best.ref;
}

/**
 * The examples this server can offer: each only when its field is there. Genres are looked up among the library's by
 * name; without one the example asks for it. Presets are chosen by how they move, never by name.
 */
export function ruleExamples({ fields, presets, genres }: { fields: readonly RuleField[]; presets: readonly GalleryPreset[]; genres: readonly { value: string; label: string }[] }): RuleExample[] {
  const has = (id: string) => fields.find((f) => f.field === id);
  const genre = (word: string) => genres.find((g) => g.label.toLowerCase() === word) ?? genres.find((g) => g.label.toLowerCase().includes(word)) ?? null;
  const lively = presetBy(presets, "lively");
  const calm = presetBy(presets, "calm");
  const out: RuleExample[] = [];
  const genreRule = (key: string, word: string, title: string, description: string, action: RuleAction) => {
    if (!has("genre")) return;
    const found = genre(word);
    out.push({
      key,
      title,
      description,
      rule: { name: title, conditions: { all: [{ field: "genre", op: "is", value: found ? [found.value] : [] }] }, action },
      missing: found ? null : `Your library has no genre called ${word[0].toUpperCase()}${word.slice(1)}: choose the genre.`,
    });
  };
  genreRule("metal", "metal", "Metal", "Metal gets a lively preset at full strength.", { ...(lively ? { preset: lively } : {}), intensity: 1 });
  genreRule("ambient", "ambient", "Ambient", "Ambient music gets something calm and soft.", { ...(calm ? { preset: calm } : {}), intensity: 0.4 });
  const version = has("version");
  if (version?.choices?.some((c) => c.value === "nightcore")) {
    out.push({ key: "nightcore", title: "Nightcore", description: "Nightcore and sped-up versions get something fast and colorful.", rule: { name: "Nightcore", conditions: { all: [{ field: "version", op: "is", value: ["nightcore", ...(version.choices.some((c) => c.value === "sped_up") ? ["sped_up"] : [])] }] }, action: { ...(lively ? { preset: lively } : {}), palette: "procedural", intensity: 0.9 } }, missing: null });
  }
  if (has("time")) {
    out.push({ key: "evening", title: "Evenings", description: "From nine in the evening it gets calm and dimmer.", rule: { name: "Evenings", conditions: { all: [{ field: "time", op: "between", value: ["21:00", "06:00"] }] }, action: { ...(calm ? { preset: calm } : {}), brightness: 0.6 } }, missing: null });
  }
  if (has("has_video")) {
    out.push({ key: "video", title: "Music videos", description: "A song with a music video shows the video.", rule: { name: "Music videos", conditions: { all: [{ field: "has_video", op: "is", value: true }] }, action: { mode: "video" } }, missing: null });
  }
  return out;
}

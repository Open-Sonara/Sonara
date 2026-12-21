/**
 * The only way into the engine: whatever comes from a file, the server, a module or an editor becomes a document that
 * is safe to run, with a list of what was changed. Never throws. What it returns normalizes to itself.
 */
import { CATALOG, transitionById } from "./catalog";
import { normalizeHex } from "./color";
import { BLENDS, CAMERA_PARAMS, CATEGORIES, LAYER_PARAMS, MASKS, PALETTE_PARAMS, SCENE_PARAMS, TRANSFORM_PARAMS } from "./common";
import { controlTypeOf, controlValue } from "./controls";
import { CURVES } from "./curves";
import { accessibilityFloor, atLeast, type Floor } from "./floor";
import { checkGraph } from "./graph";
import { byteLength, ID, LIMITS } from "./limits";
import { type Lookup, targetIn } from "./live";
import { migratePreset, migrateTimeline } from "./migrate";
import { nodeByType } from "./nodes";
import { DEFAULT_PALETTE, PALETTE_BEHAVIORS, PALETTE_SOURCES } from "./palette";
import { cleanColor, cleanNumber, cleanText, cleanValue, round, type NumberParam, type ParamList, type ParamSpec, type ParamValues, type Remark } from "./schema";
import { SOURCES } from "./sources";
import { CHOICE_TARGETS, MARKER_KINDS, TIMELINE_EASES } from "./timeline";
import {
  FLASHING,
  MOTIONS,
  PRESET_FORMAT,
  PRESET_VERSION,
  TIMELINE_FORMAT,
  TIMELINE_VERSION,
  type Asset,
  type Control,
  type Effect,
  type Flashing,
  type Graph,
  type Layer,
  type Mapping,
  type Marker,
  type Mask,
  type Motion,
  type Note,
  type PaletteSpec,
  type PresetDocument,
  type PresetMeta,
  type Scene,
  type TimelineDocument,
  type TimelineKey,
  type TimelineTrack,
} from "./types";

export type ErrorCode = "not_an_object" | "wrong_format" | "newer_version" | "too_large" | "nothing_known";
export interface NormalizeError {
  code: ErrorCode;
  message: string;
}
export type Normalized<T> = { doc: T; notes: Note[]; error?: undefined } | { doc?: undefined; notes: Note[]; error: NormalizeError };

type Raw = Record<string, unknown>;
const MAX_NOTES = 200;
const LIST_LIMIT = 4000;

const fail = (code: ErrorCode, message: string): { error: NormalizeError; notes: Note[] } => ({ error: { code, message }, notes: [] });
const isObject = (value: unknown): value is Raw => typeof value === "object" && value !== null && !Array.isArray(value);
const object = (value: unknown): Raw => (isObject(value) ? value : {});
const get = (raw: Raw, key: string): unknown => (Object.hasOwn(raw, key) ? raw[key] : undefined);
/** Something from the document inside a sentence. */
const quoted = (value: unknown, max = 40): string => cleanText(typeof value === "string" ? value : "", max);

class Notes {
  readonly list: Note[] = [];
  add(path: string, code: string, message: string): void {
    if (this.list.length < MAX_NOTES) this.list.push({ path, code, message });
  }
  remark(path: string): Remark {
    return (code, detail) => this.add(path, code, `${path} ${detail}.`);
  }
}

/** Plain data without getters, prototypes or circles, or null. Images are taken along unread. */
function plain(input: unknown, limit: number): Raw | "large" | null {
  try {
    if (!isObject(input)) return null;
    const { assets, ...rest } = input;
    const text = JSON.stringify(rest);
    if (typeof text !== "string") return null;
    if (byteLength(text) > limit) return "large";
    const out: unknown = JSON.parse(text);
    if (!isObject(out)) return null;
    if (Array.isArray(assets)) out.assets = assets.slice(0, LIMITS.assets + 1).map((a) => (isObject(a) ? { id: a.id, name: a.name, mime: a.mime, data: a.data } : null));
    return out;
  } catch {
    // Circles, BigInt, getters that throw, nesting without end.
    return null;
  }
}

/** Turns "My Layer 2" into "my-layer-2"; null when nothing is left. */
function slug(value: unknown): string | null {
  if (typeof value !== "string") return null;
  if (ID.test(value)) return value;
  const id = value
    .slice(0, 200)
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^[^a-z]+/, "")
    .slice(0, 40)
    .replace(/-+$/, "");
  return ID.test(id) ? id : null;
}

/** Gives every entry of a list a name of its own. */
class Names {
  private readonly used = new Set<string>();
  /** Old name → new name, first come first served: paths elsewhere in the document use the old ones. */
  readonly renamed = new Map<string, string>();

  take(wanted: unknown, fallback: string): string {
    const base = slug(wanted) ?? fallback;
    let id = base;
    for (let n = 2; this.used.has(id); n += 1) id = `${base.slice(0, 36)}-${n}`;
    this.used.add(id);
    if (typeof wanted === "string" && !this.renamed.has(wanted)) this.renamed.set(wanted, id);
    return id;
  }
}

function listOf(value: unknown, limit: number, path: string, notes: Notes, what: string): unknown[] {
  if (value === undefined) return [];
  if (!Array.isArray(value)) {
    notes.add(path, "type", `${path} is not a list.`);
    return [];
  }
  if (value.length > limit) notes.add(path, "limit", `Only ${limit} ${what} fit; ${value.length - limit} were left out.`);
  return value.slice(0, limit);
}

function valuesOf(specs: ParamList, raw: Raw, path: string, notes: Notes): ParamValues {
  const out: ParamValues = {};
  for (const spec of specs) {
    const value = get(raw, spec.key);
    out[spec.key] = value === undefined ? cleanValue(spec, spec.default) : cleanValue(spec, value, notes.remark(`${path}.${spec.key}`));
  }
  for (const key of Object.keys(raw)) if (!specs.some((s) => s.key === key)) notes.add(path, "unknown_key", `${path} has a setting this version doesn’t know: ${quoted(key)}.`);
  return out;
}

const pick = <T extends { id: string }>(list: readonly T[], value: unknown, fallback: string, path: string, notes: Notes): string => {
  if (typeof value === "string" && list.some((e) => e.id === value)) return value;
  if (value !== undefined) notes.add(path, "choice", `${path} is not one of the choices.`);
  return fallback;
};
const num = (raw: Raw, key: string, fallback: number, min: number, max: number, path: string, notes: Notes): number => {
  const value = get(raw, key);
  return value === undefined ? fallback : cleanNumber(value, { type: "number", default: fallback, min, max }, notes.remark(`${path}.${key}`));
};
const bool = (raw: Raw, key: string, fallback: boolean): boolean => {
  const value = get(raw, key);
  return typeof value === "boolean" ? value : fallback;
};
const words = (raw: Raw, key: string, max: number, notes: Notes, path: string, lines = false): string => {
  const value = get(raw, key);
  return value === undefined || value === null ? "" : cleanText(value, max, notes.remark(`${path}.${key}`), lines).trim();
};
const numberSpec = (specs: ParamList, key: string) => specs.find((s) => s.key === key) as NumberParam;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const BAND = { key: "band", label: "", type: "band", default: { from: 60, to: 120 } } as const satisfies ParamSpec;
const MODES = ["set", "add", "multiply"] as const;

/** What a connection's min and max may be. */
function rangeOf(spec: ParamSpec, mode: Mapping["mode"]): [number, number] {
  if (mode === "multiply") return [-100, 100];
  if (spec.type !== "number" && spec.type !== "integer") return [0, 1];
  const { min, max } = spec;
  return mode === "add" ? [min - max, max - min] : [min, max];
}

interface CleanScene {
  scene: Scene;
  /** Paths of the document → paths after renaming layers and leaving out effects. "" = what it meant is gone. */
  remap: (target: string) => string;
  /** It had layers, and none is known here. */
  unknown: boolean;
}

class Cleaner {
  private codeBytes = 0;

  constructor(
    private readonly notes: Notes,
    private readonly lookup: Lookup,
    private readonly assets: ReadonlySet<string>,
  ) {}

  private params(specs: ParamList, raw: Raw, path: string): ParamValues {
    const out = valuesOf(specs, raw, path, this.notes);
    for (const spec of specs) {
      const value = out[spec.key];
      if (spec.type === "code") {
        const bytes = byteLength(value as string);
        if (this.codeBytes + bytes > LIMITS.code_total_bytes) {
          this.notes.add(`${path}.${spec.key}`, "size", `There is more than ${LIMITS.code_total_bytes / 1024} KB of code in this preset.`);
          out[spec.key] = spec.default;
        } else this.codeBytes += bytes;
      } else if (spec.type === "image" && (value as string).startsWith("asset:")) {
        const id = (value as string).slice(6);
        if (this.assets.has(id) || UUID.test(id)) continue;
        this.notes.add(`${path}.${spec.key}`, "image", `The image ${id} isn’t in the file.`);
        out[spec.key] = "";
      }
    }
    return out;
  }

  /** Effects, and where each one of the document went (paths count them). */
  private effects(value: unknown, limit: number, path: string): { list: Effect[]; places: Map<number, number> } {
    const list: Effect[] = [];
    const places = new Map<number, number>();
    listOf(value, limit, path, this.notes, "effects").forEach((entry, i) => {
      const raw = object(entry);
      const type = get(raw, "type");
      const spec = typeof type === "string" ? this.lookup.effect(type)?.spec : undefined;
      if (!spec) return this.notes.add(`${path}.${i}`, "unknown_effect", `This version has no effect “${quoted(type)}”; it was left out.`);
      places.set(i, list.length);
      list.push({ type: spec.type, enabled: bool(raw, "enabled", true), params: this.params(spec.params, object(get(raw, "params")), `${path}.${i}.params`) });
    });
    return { list, places };
  }

  private mask(value: unknown, path: string): Mask | undefined {
    if (value === undefined || value === null) return undefined;
    const raw = object(value);
    const type = get(raw, "type");
    if (!MASKS.some((m) => m.id === type)) {
      this.notes.add(path, "choice", "There is no such mask; it was left out.");
      return undefined;
    }
    return {
      type: type as Mask["type"],
      ...(type === "layer" ? { layer: quoted(get(raw, "layer"), 100) } : {}),
      size: num(raw, "size", 0.8, 0, 2, path, this.notes),
      feather: num(raw, "feather", 0.05, 0, 1, path, this.notes),
      invert: bool(raw, "invert", false),
    };
  }

  private palette(value: unknown, path: string): PaletteSpec {
    const raw = object(value);
    const d = DEFAULT_PALETTE;
    const list = get(raw, "colors");
    let colors = Array.isArray(list) ? list.slice(0, 6).flatMap((c) => normalizeHex(c)?.slice(0, 7) ?? []) : [];
    if (colors.length === 1) colors = [colors[0], colors[0]];
    if (list !== undefined && colors.length < 2) this.notes.add(`${path}.colors`, "color", "The palette has no usable colors; standard ones were taken.");
    return {
      source: pick(PALETTE_SOURCES, get(raw, "source"), d.source, `${path}.source`, this.notes),
      colors: colors.length >= 2 ? colors : [...d.colors],
      background: normalizeHex(get(raw, "background"))?.slice(0, 7) ?? d.background,
      text: normalizeHex(get(raw, "text"))?.slice(0, 7) ?? d.text,
      behavior: pick(PALETTE_BEHAVIORS, get(raw, "behavior"), d.behavior, `${path}.behavior`, this.notes),
      speed: num(raw, "speed", numberSpec(PALETTE_PARAMS, "speed").default, 0, 1, path, this.notes),
      shift: num(raw, "shift", 0, 0, 1, path, this.notes),
      monochrome: bool(raw, "monochrome", false),
      contrast: get(raw, "contrast") === "high" ? "high" : "normal",
    };
  }

  /** `backend`: only layers that can be drawn with it stay (for the replacement scene). */
  scene(value: unknown, path: string, backend?: "canvas2d"): CleanScene {
    const raw = object(value);
    const { notes } = this;
    const names = new Names();
    const layers: Layer[] = [];
    const layerEffects = new Map<string, Map<number, number>>();
    let missing = 0;
    listOf(get(raw, "layers"), LIMITS.layers, `${path}.layers`, notes, "layers").forEach((entry, i) => {
      const at = `${path}.layers.${i}`;
      const r = object(entry);
      const type = get(r, "type");
      const spec = typeof type === "string" ? this.lookup.layer(type)?.spec : undefined;
      if (!spec || (backend && !spec.backends.includes(backend))) {
        missing += 1;
        return notes.add(at, "unknown_layer", spec ? `“${spec.label}” needs WebGL 2 and can’t be in the replacement.` : `This version has no layer “${quoted(type)}”; it was left out.`);
      }
      const id = names.take(get(r, "id"), slug(spec.type) ?? "layer");
      const effects = this.effects(get(r, "effects"), LIMITS.layer_effects, `${at}.effects`);
      layerEffects.set(id, effects.places);
      const name = words(r, "name", LIMITS.label, notes, at);
      const mask = this.mask(get(r, "mask"), `${at}.mask`);
      layers.push({
        id,
        type: spec.type,
        ...(name ? { name } : {}),
        visible: bool(r, "visible", true),
        opacity: num(r, "opacity", numberSpec(LAYER_PARAMS, "opacity").default, 0, 1, at, notes),
        blend: pick(BLENDS, get(r, "blend"), "normal", `${at}.blend`, notes),
        transform: valuesOf(TRANSFORM_PARAMS, object(get(r, "transform")), `${at}.transform`, notes) as unknown as Layer["transform"],
        ...(mask ? { mask } : {}),
        params: this.params(spec.params, object(get(r, "params")), `${at}.params`),
        ...(effects.list.length ? { effects: effects.list } : {}),
      });
    });
    for (const layer of layers) {
      if (layer.mask?.type !== "layer") continue;
      const wanted = names.renamed.get(layer.mask.layer ?? "") ?? layer.mask.layer;
      if (wanted === layer.id || !layers.some((l) => l.id === wanted)) {
        notes.add(`${path}.layers`, "unknown_target", `The mask of “${layer.id}” is a layer that isn’t there; it was left out.`);
        delete layer.mask;
      } else layer.mask.layer = wanted;
    }
    const effects = this.effects(get(raw, "effects"), LIMITS.effects, `${path}.effects`);

    const move = (places: Map<number, number> | undefined, index: string) => (/^\d$/.test(index) ? String(places?.get(Number(index)) ?? "") : "");
    const remap = (target: string): string => {
      const p = target.split(".");
      if (p[0] === "layers" && p.length > 2) {
        p[1] = names.renamed.get(p[1]) ?? p[1];
        if (p[2] === "effects") p[3] = move(layerEffects.get(p[1]), p[3] ?? "");
      } else if (p[0] === "effects") p[1] = move(effects.places, p[1] ?? "");
      return p.includes("") ? "" : p.join(".");
    };

    const background = get(object(get(raw, "background")), "color");
    const camera = get(raw, "camera");
    const { min, max } = numberSpec(SCENE_PARAMS, "speed");
    const scene: Scene = {
      background: { color: background === undefined ? "palette:bg" : cleanColor(background, "palette:bg", notes.remark(`${path}.background.color`)) },
      layers,
      effects: effects.list,
      ...(isObject(camera) ? { camera: valuesOf(CAMERA_PARAMS, camera, `${path}.camera`, notes) } : {}),
      palette: this.palette(get(raw, "palette"), `${path}.palette`),
      mappings: [],
      speed: num(raw, "speed", 1, min, max, path, notes),
    };
    scene.mappings = this.mappings(get(raw, "mappings"), `${path}.mappings`, scene, remap);
    const graph = this.graph(get(raw, "graph"), `${path}.graph`, scene, remap);
    if (graph) scene.graph = graph;
    const transition = get(raw, "transition");
    if (isObject(transition)) {
      const type = get(transition, "type");
      if (typeof type === "string" && transitionById(type)) scene.transition = { type, duration: num(transition, "duration", 1.5, 0, 10, `${path}.transition`, notes) };
      else notes.add(`${path}.transition`, "choice", "There is no such transition; the usual one is taken.");
    }
    return { scene, remap, unknown: missing > 0 && !layers.length };
  }

  private mappings(value: unknown, path: string, scene: Scene, remap: (target: string) => string): Mapping[] {
    const names = new Names();
    const out: Mapping[] = [];
    listOf(value, LIMITS.mappings, path, this.notes, "connections").forEach((entry, i) => {
      const raw = object(entry);
      const at = `${path}.${i}`;
      const source = get(raw, "source");
      if (!SOURCES.some((s) => s.id === source)) return this.notes.add(at, "unknown_source", `There is nothing called “${quoted(source)}” in the music; the connection was left out.`);
      const wanted = quoted(get(raw, "target"), 120);
      const target = remap(wanted);
      const spec = target ? targetIn(scene, target, this.lookup)?.spec : undefined;
      if (!spec?.animatable) return this.notes.add(at, "unknown_target", `A connection moves something that can’t be moved (${wanted}); it was left out.`);
      const mode = MODES.find((m) => m === get(raw, "mode")) ?? "set";
      const [lo, hi] = rangeOf(spec, mode);
      const band = get(raw, "band");
      out.push({
        id: names.take(get(raw, "id"), "m"),
        enabled: bool(raw, "enabled", true),
        source: source as string,
        ...(source === "band" ? { band: cleanValue(BAND, band === undefined ? BAND.default : band, this.notes.remark(`${at}.band`)) as Mapping["band"] } : {}),
        target,
        mode,
        min: num(raw, "min", mode === "multiply" ? 1 : lo, lo, hi, at, this.notes),
        max: num(raw, "max", mode === "multiply" ? 1 : hi, lo, hi, at, this.notes),
        sensitivity: num(raw, "sensitivity", 1, 0, 4, at, this.notes),
        threshold: num(raw, "threshold", 0, 0, 0.95, at, this.notes),
        invert: bool(raw, "invert", false),
        curve: pick(CURVES, get(raw, "curve"), "linear", `${at}.curve`, this.notes),
        attack: num(raw, "attack", 80, 0, 10_000, at, this.notes),
        release: num(raw, "release", 300, 0, 10_000, at, this.notes),
      });
    });
    return out;
  }

  private graph(value: unknown, path: string, scene: Scene, remap: (target: string) => string): Graph | undefined {
    if (!isObject(value)) return undefined;
    const names = new Names();
    const nodes: Graph["nodes"] = [];
    listOf(get(value, "nodes"), LIMITS.nodes, `${path}.nodes`, this.notes, "nodes").forEach((entry, i) => {
      const raw = object(entry);
      const at = `${path}.nodes.${i}`;
      const type = get(raw, "type");
      const definition = typeof type === "string" ? nodeByType(type) : null;
      if (!definition) return this.notes.add(at, "unknown_node", `This version has no node “${quoted(type)}”; it was left out.`);
      const params = this.params(definition.params, object(get(raw, "params")), `${at}.params`);
      if (definition.group === "output" && params.target) {
        const target = remap(params.target as string);
        const spec = target ? targetIn(scene, target, this.lookup)?.spec : undefined;
        const fits = definition.type === "output_color" ? spec?.type === "color" : spec?.animatable;
        if (!fits) this.notes.add(at, "unknown_target", `A node moves something that can’t be moved (${quoted(params.target, 120)}).`);
        params.target = fits ? target : "";
      }
      nodes.push({
        id: names.take(get(raw, "id"), definition.type),
        type: definition.type,
        x: num(raw, "x", 0, -100_000, 100_000, at, this.notes),
        y: num(raw, "y", 0, -100_000, 100_000, at, this.notes),
        params,
      });
    });
    if (!nodes.length) return undefined;
    const port = (ref: unknown): string => {
      const [node, name = ""] = quoted(ref, 120).split(".", 2);
      return `${names.renamed.get(node) ?? node}.${name}`;
    };
    const wanted = listOf(get(value, "edges"), LIST_LIMIT, `${path}.edges`, this.notes, "connections").map((e) => ({ from: port(get(object(e), "from")), to: port(get(object(e), "to")) }));
    const { edges, problems } = checkGraph({ nodes, edges: wanted });
    for (const problem of problems) this.notes.add(`${path}.${problem.path}`, problem.code, problem.message);
    return { nodes, edges };
  }

  controls(value: unknown, scene: Scene, remap: (target: string) => string): Control[] {
    const names = new Names();
    const out: Control[] = [];
    listOf(value, LIMITS.controls, "controls", this.notes, "controls").forEach((entry, i) => {
      const raw = object(entry);
      const at = `controls.${i}`;
      const targets: Control["targets"] = [];
      let type: Control["type"] | null = null;
      for (const t of listOf(get(raw, "targets"), LIMITS.control_targets, `${at}.targets`, this.notes, "targets")) {
        const wanted = quoted(get(object(t), "path"), 120);
        const path = remap(wanted);
        const spec = path ? targetIn(scene, path, this.lookup)?.spec : undefined;
        const kind = spec ? controlTypeOf(spec) : null;
        if (!spec || !kind || (type && kind !== type)) {
          this.notes.add(at, "unknown_target", `A control changes something it can’t (${wanted}).`);
          continue;
        }
        type ??= kind;
        if (kind === "number") {
          const [lo, hi] = rangeOf(spec, "set");
          targets.push({ path, min: num(object(t), "min", lo, lo, hi, at, this.notes), max: num(object(t), "max", hi, lo, hi, at, this.notes) });
        } else targets.push({ path });
      }
      if (!type) return this.notes.add(at, "empty", "A control that changes nothing was left out.");
      const help = words(raw, "help", LIMITS.note, this.notes, at);
      out.push({
        id: names.take(get(raw, "id"), "control"),
        label: words(raw, "label", LIMITS.label, this.notes, at) || targets[0].path.split(".").pop()!,
        ...(help ? { help } : {}),
        type,
        targets,
        default: controlValue(scene, { type, targets }, this.lookup)!,
      });
    });
    return out;
  }
}

const MIMES = ["image/webp", "image/png", "image/jpeg"] as const;

function assetsOf(value: unknown, notes: Notes): Asset[] {
  const out: Asset[] = [];
  let bytes = 0;
  listOf(value, LIMITS.assets, "assets", notes, "images").forEach((entry, i) => {
    const raw = object(entry);
    const id = get(raw, "id");
    const mime = MIMES.find((m) => m === get(raw, "mime"));
    const data = get(raw, "data");
    if (typeof id !== "string" || !/^[a-zA-Z0-9_-]{1,64}$/.test(id) || out.some((a) => a.id === id) || !mime || typeof data !== "string")
      return notes.add(`assets.${i}`, "image", "An image in the file can’t be used; it was left out.");
    const size = Math.floor((data.length * 3) / 4);
    if (bytes + size > LIMITS.asset_bytes) return notes.add(`assets.${i}`, "size", `The images are larger than ${LIMITS.asset_bytes / 1_000_000} MB together; one was left out.`);
    if (!/^[A-Za-z0-9+/]+={0,2}$/.test(data)) return notes.add(`assets.${i}`, "image", "An image in the file is damaged; it was left out.");
    bytes += size;
    const name = get(raw, "name");
    out.push({ id, name: typeof name === "string" ? cleanText(name, LIMITS.name).trim() : "", mime, data });
  });
  return out;
}

/** Only a web address, and only to show: nothing is loaded from it. */
function homepageOf(raw: Raw): string | undefined {
  const value = get(raw, "homepage");
  if (typeof value !== "string" || value.length > LIMITS.homepage) return undefined;
  try {
    const url = new URL(value);
    return (url.protocol === "https:" || url.protocol === "http:") && !url.username && !url.password && url.href.length <= LIMITS.homepage ? url.href : undefined;
  } catch {
    return undefined;
  }
}

function metaOf(value: unknown, notes: Notes): PresetMeta {
  const raw = object(value);
  const version = get(raw, "version");
  const tags: string[] = [];
  for (const tag of listOf(get(raw, "tags"), LIMITS.tags, "meta.tags", notes, "tags")) {
    const text = typeof tag === "string" ? cleanText(tag, LIMITS.tag).trim() : "";
    if (text && !tags.some((t) => t.toLowerCase() === text.toLowerCase())) tags.push(text);
  }
  const homepage = homepageOf(raw);
  const from = get(raw, "based_on");
  const based = isObject(from) ? { name: words(from, "name", LIMITS.name, notes, "meta.based_on"), author: words(from, "author", LIMITS.author, notes, "meta.based_on") } : null;
  return {
    name: words(raw, "name", LIMITS.name, notes, "meta") || "Untitled",
    description: words(raw, "description", LIMITS.description, notes, "meta", true),
    author: words(raw, "author", LIMITS.author, notes, "meta"),
    version: typeof version === "string" && /^\d{1,4}\.\d{1,4}\.\d{1,4}$/.test(version) ? version : "1.0.0",
    license: words(raw, "license", LIMITS.license, notes, "meta"),
    category: pick(CATEGORIES, get(raw, "category"), "abstract", "meta.category", notes),
    tags,
    ...(homepage ? { homepage } : {}),
    ...(based?.name ? { based_on: based } : {}),
  };
}

/** Documents that came out of here: showing one again doesn't check it again. Nobody changes them in place. */
const checked = new WeakSet<object>();

export function normalize(input: unknown, lookup: Lookup = CATALOG): Normalized<PresetDocument> {
  if (typeof input === "object" && input !== null && lookup === CATALOG && checked.has(input)) return { doc: input as PresetDocument, notes: [] };
  const raw = plain(input, LIMITS.document_bytes);
  if (raw === "large") return fail("too_large", `The preset is larger than ${LIMITS.document_bytes / 1024} KB.`);
  if (!raw) return fail("not_an_object", "This isn’t a preset.");
  if (get(raw, "format") !== PRESET_FORMAT) return fail("wrong_format", "This isn’t a Sonara visualizer preset.");
  const migrated = migratePreset(raw);
  if ("problem" in migrated)
    return migrated.problem === "newer_version" ? fail("newer_version", "This preset was made with a newer version of Sonara.") : fail("wrong_format", "This isn’t a Sonara visualizer preset.");
  const { doc } = migrated;
  const notes = new Notes();
  const assets = assetsOf(get(doc, "assets"), notes);
  const cleaner = new Cleaner(notes, lookup, new Set(assets.map((a) => a.id)));
  const { scene, remap, unknown } = cleaner.scene(get(doc, "scene"), "scene");
  if (unknown) return { ...fail("nothing_known", "This version of Sonara knows none of the preset’s layers."), notes: notes.list };
  const fallback = isObject(get(doc, "fallback")) ? cleaner.scene(get(doc, "fallback"), "fallback", "canvas2d").scene : null;

  const said = object(get(doc, "accessibility"));
  const claimed: Floor = {
    flashing: FLASHING.find((f) => f === get(said, "flashing")) ?? ("none" satisfies Flashing),
    motion: MOTIONS.find((m) => m === get(said, "motion")) ?? ("still" satisfies Motion),
  };
  let floor = accessibilityFloor(scene, lookup);
  if (fallback) floor = atLeast(floor, accessibilityFloor(fallback, lookup));
  const accessibility = atLeast(claimed, floor);
  for (const key of ["flashing", "motion"] as const) {
    if (get(said, key) === undefined || accessibility[key] === claimed[key]) continue;
    notes.add(`accessibility.${key}`, "floor", `The preset ${key === "flashing" ? "flashes" : "moves"} more than it says: “${accessibility[key]}” instead of “${claimed[key]}”.`);
  }
  const note = words(said, "note", LIMITS.note, notes, "accessibility");

  const out: PresetDocument = {
    format: PRESET_FORMAT,
    version: PRESET_VERSION,
    meta: metaOf(get(doc, "meta"), notes),
    accessibility: { ...accessibility, ...(note ? { note } : {}) },
    scene,
    controls: cleaner.controls(get(doc, "controls"), scene, remap),
    ...(fallback?.layers.length ? { fallback } : {}),
    ...(assets.length ? { assets } : {}),
  };
  if (lookup === CATALOG) checked.add(out);
  return { doc: out, notes: notes.list };
}

// ---------------------------------------------------------------------------------------------------------------------

const PRESET_REF = /^(?:builtin:[a-z][a-z0-9_-]{0,39}|preset:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/;
/** Shape only: whether a path exists depends on the preset that runs. */
const TARGET =
  /^(?:layers\.[a-z][a-z0-9_-]{0,39}\.(?:opacity|visible|params\.[a-z][a-z0-9_]{0,39}|transform\.[a-z_]{1,20}|effects\.\d\.[a-z][a-z0-9_]{0,39})|effects\.\d\.[a-z][a-z0-9_]{0,39}|camera\.[a-z_]{1,20}|palette\.shift|scene\.speed)$/;
const DAY = 86_400;

/** "artwork" or "#112233,#445566": what a palette key may say. */
function paletteChoice(value: string): boolean {
  if (PALETTE_SOURCES.some((s) => s.id === value)) return true;
  const list = value.split(",");
  return list.length >= 2 && list.length <= 6 && list.every((c) => /^#[0-9a-f]{6}$/.test(c));
}

export function normalizeTimeline(input: unknown): Normalized<TimelineDocument> {
  const raw = plain(input, LIMITS.document_bytes);
  if (raw === "large") return fail("too_large", `The timeline is larger than ${LIMITS.document_bytes / 1024} KB.`);
  if (!raw) return fail("not_an_object", "This isn’t a timeline.");
  if (get(raw, "format") !== TIMELINE_FORMAT) return fail("wrong_format", "This isn’t a Sonara visualizer timeline.");
  const migrated = migrateTimeline(raw);
  if ("problem" in migrated)
    return migrated.problem === "newer_version" ? fail("newer_version", "This timeline was made with a newer version of Sonara.") : fail("wrong_format", "This isn’t a Sonara visualizer timeline.");
  const { doc } = migrated;
  const notes = new Notes();
  const meta = object(get(doc, "meta"));
  const recording = object(get(doc, "recording"));
  const duration = num(recording, "duration", 0, 0, DAY, "recording", notes);
  const last = duration > 0 ? duration : DAY;

  const markerNames = new Names();
  const markers: Marker[] = [];
  listOf(get(doc, "markers"), LIMITS.markers, "markers", notes, "markers").forEach((entry, i) => {
    const r = object(entry);
    if (typeof get(r, "time") !== "number") return notes.add(`markers.${i}`, "type", "A marker without a time was left out.");
    const time = num(r, "time", 0, 0, last, `markers.${i}`, notes);
    const end = get(r, "end") === undefined ? undefined : num(r, "end", time, time, last, `markers.${i}`, notes);
    markers.push({
      id: markerNames.take(get(r, "id"), "marker"),
      time,
      ...(end !== undefined && end > time ? { end } : {}),
      kind: pick(MARKER_KINDS, get(r, "kind"), "custom", `markers.${i}.kind`, notes),
      label: words(r, "label", LIMITS.label, notes, `markers.${i}`),
      basis: get(r, "basis") === "estimated" ? "estimated" : "person",
    });
  });
  markers.sort((a, b) => a.time - b.time);

  const trackNames = new Names();
  const tracks: TimelineTrack[] = [];
  let left: number = LIMITS.timeline_keys;
  listOf(get(doc, "tracks"), LIMITS.timeline_tracks, "tracks", notes, "tracks").forEach((entry, i) => {
    const r = object(entry);
    const target = quoted(get(r, "target"), 120);
    const kind = CHOICE_TARGETS.find((t) => t === target);
    if (!kind && !TARGET.test(target)) return notes.add(`tracks.${i}`, "unknown_target", `A track moves something that doesn’t exist (${target}); it was left out.`);
    const fits = (value: string) => (kind === "preset" ? PRESET_REF.test(value) : kind === "palette" ? paletteChoice(value) : transitionById(value) !== null);
    const keys = new Map<number, TimelineKey>();
    for (const k of listOf(get(r, "keys"), left, `tracks.${i}.keys`, notes, "keys")) {
      const time = get(object(k), "time");
      let value = get(object(k), "value");
      if (typeof value === "number" && Number.isFinite(value)) value = round(Math.max(-10_000, Math.min(10_000, value)));
      if (typeof time !== "number" || !Number.isFinite(time) || (kind ? typeof value !== "string" || !fits(value) : typeof value !== "number")) {
        notes.add(`tracks.${i}.keys`, "type", "A key without a usable time or value was left out.");
        continue;
      }
      const at = round(Math.max(0, Math.min(last, time)));
      const ease = TIMELINE_EASES.find((e) => e === get(object(k), "ease")) ?? (kind ? "hold" : "linear");
      // Two at the same time: the later one in the list counts.
      keys.set(at, { time: at, value: value as number | string, ease });
    }
    left -= keys.size;
    tracks.push({ id: trackNames.take(get(r, "id"), "track"), target, enabled: bool(r, "enabled", true), keys: [...keys.values()].sort((a, b) => a.time - b.time) });
  });

  const isrc = words(recording, "isrc", 12, notes, "recording").toUpperCase();
  const mbid = words(recording, "mbid", 36, notes, "recording").toLowerCase();
  return {
    doc: {
      format: TIMELINE_FORMAT,
      version: TIMELINE_VERSION,
      meta: {
        name: words(meta, "name", LIMITS.name, notes, "meta") || "Untitled",
        description: words(meta, "description", LIMITS.description, notes, "meta", true),
        author: words(meta, "author", LIMITS.author, notes, "meta"),
        license: words(meta, "license", LIMITS.license, notes, "meta"),
      },
      recording: {
        title: words(recording, "title", 300, notes, "recording"),
        artist: words(recording, "artist", 300, notes, "recording"),
        duration,
        ...(/^[A-Z]{2}[A-Z0-9]{3}\d{7}$/.test(isrc) ? { isrc } : {}),
        ...(UUID.test(mbid) ? { mbid } : {}),
      },
      markers,
      tracks,
    },
    notes: notes.list,
  };
}

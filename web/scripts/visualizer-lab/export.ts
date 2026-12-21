/** What the engine writes for others: the catalog and the built-in presets for the server, the format as JSON Schema. */
import { BUILTIN, loadBuiltin } from "@/lib/visualizer/presets/index";
import { buildCatalog, type Catalog } from "@/lib/visualizer/scene/catalog";
import { ID, LIMITS } from "@/lib/visualizer/scene/limits";
import type { ParamList, ParamSpec } from "@/lib/visualizer/scene/schema";
import { FLASHING, MOTIONS, PRESET_FORMAT, PRESET_VERSION, type PresetDocument } from "@/lib/visualizer/scene/types";

export async function builtinPresets(): Promise<Record<string, PresetDocument>> {
  const out: Record<string, PresetDocument> = {};
  for (const { id } of BUILTIN) {
    const doc = await loadBuiltin(id);
    if (!doc) throw new Error(`The built-in preset "${id}" can't be read.`);
    out[id] = doc;
  }
  return out;
}

export type Schema = { [key: string]: unknown };

const COLOR = { $ref: "#/$defs/Color" };
const str = (max: number, more: Schema = {}): Schema => ({ type: "string", maxLength: max, ...more });
const num = (minimum: number, maximum: number, fallback?: number, more: Schema = {}): Schema => ({ type: "number", minimum, maximum, ...(fallback === undefined ? {} : { default: fallback }), ...more });
const object = (properties: Schema, required: string[] = [], more: Schema = {}): Schema => ({ type: "object", additionalProperties: false, ...(required.length ? { required } : {}), properties, ...more });
const list = (items: Schema, maxItems: number, more: Schema = {}): Schema => ({ type: "array", maxItems, items, ...more });
const id = { type: "string", pattern: ID.source };

function paramSchema(spec: ParamSpec): Schema {
  const about: Schema = { title: spec.label, ...(spec.help ? { description: spec.help } : {}), default: spec.default };
  switch (spec.type) {
    case "number":
    case "integer":
      return { ...about, type: spec.type, minimum: spec.min, maximum: spec.max };
    case "boolean":
      return { ...about, type: "boolean" };
    case "choice":
      return { ...about, enum: spec.choices.map((c) => c.value) };
    case "color":
      return { ...about, ...COLOR };
    case "gradient":
      return { ...about, $ref: "#/$defs/Gradient" };
    case "text":
      return { ...about, type: "string", maxLength: spec.max_length };
    case "image":
      return { ...about, type: "string", pattern: "^(artwork|asset:[A-Za-z0-9_-]{1,64})?$" };
    case "band":
      return { ...about, $ref: "#/$defs/Band" };
    case "code":
      return { ...about, type: "string", maxLength: LIMITS.code_bytes };
  }
}
const paramsSchema = (specs: ParamList): Schema => object(Object.fromEntries(specs.map((spec) => [spec.key, paramSchema(spec)])));

/** `params` by type: what a layer of type "bars" can be set to is only checked for layers of that type. */
const byType = (types: readonly { type: string; label: string; params: ParamList }[]): Schema[] =>
  types.map(({ type, label, params }) => ({ if: { properties: { type: { const: type } }, required: ["type"] }, then: { title: label, properties: { params: paramsSchema(params) } } }));

export function presetSchema(catalog: Catalog): Schema {
  const { layers, effects, nodes, sources, curves, blends, masks, transitions, palette, categories } = catalog;
  const ids = (items: readonly { id: string }[]) => ({ enum: items.map((item) => item.id) });
  const common = (specs: ParamList) => Object.fromEntries(specs.map((spec) => [spec.key, paramSchema(spec)]));
  const scene = { $ref: "#/$defs/Scene" };
  return {
    $schema: "https://json-schema.org/draft/2020-12/schema",
    $id: "https://raw.githubusercontent.com/Open-Sonara/Sonara/main/docs/visualizer-preset-schema-v1.json",
    title: "Sonara visualizer preset",
    description: `A preset of the Sonara Visualizer (*.sonara-visualizer.json). Everything except "format", "version" and the layers' "id" and "type" may be left out. At most ${LIMITS.document_bytes} bytes without images, ${LIMITS.code_total_bytes} of them shader code. Sonara reads files leniently: what it doesn't know is left out and listed.`,
    ...object(
      {
        $schema: { type: "string" },
        format: { const: PRESET_FORMAT },
        version: { const: PRESET_VERSION },
        meta: object(
          {
            name: str(LIMITS.name),
            description: str(LIMITS.description),
            author: str(LIMITS.author),
            version: str(20, { description: "1.0.0" }),
            license: str(LIMITS.license, { description: "SPDX id or words" }),
            category: ids(categories),
            tags: list(str(LIMITS.tag), LIMITS.tags),
            homepage: str(LIMITS.homepage),
            based_on: object({ name: str(LIMITS.name), author: str(LIMITS.author) }),
          },
          ["name"],
        ),
        accessibility: object({ flashing: { enum: FLASHING, description: "Never less than what Sonara works out from the layers and connections" }, motion: { enum: MOTIONS }, note: str(LIMITS.note) }),
        scene,
        controls: list({ $ref: "#/$defs/Control" }, LIMITS.controls, { description: "What people see without opening an editor" }),
        fallback: { ...scene, description: "Shown where WebGL 2 is missing, when a layer of the scene needs it" },
        assets: list(object({ id: str(64), name: str(200), mime: { enum: ["image/webp", "image/png", "image/jpeg"] }, data: { type: "string", contentEncoding: "base64" } }, ["id", "mime", "data"]), LIMITS.assets),
      },
      ["format", "version", "scene"],
    ),
    $defs: {
      Color: { type: "string", pattern: "^(#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?|palette:([0-5]|bg|text)|transparent)$", description: "#rrggbb, #rrggbbaa, or a color of the palette: palette:0 to palette:5, palette:bg, palette:text" },
      Gradient: { ...list(object({ at: num(0, 1), color: COLOR }, ["at", "color"]), LIMITS.gradient_stops), minItems: 1 },
      Band: object({ from: num(20, 20_000), to: num(20, 20_000) }, ["from", "to"], { description: "Frequencies in Hz" }),
      Scene: object({
        background: object(common(catalog.background)),
        layers: list({ $ref: "#/$defs/Layer" }, LIMITS.layers, { description: "Bottom to top" }),
        effects: list({ $ref: "#/$defs/Effect" }, LIMITS.effects),
        camera: object(common(catalog.camera)),
        palette: object({
          source: ids(palette.sources),
          colors: { ...list({ type: "string", pattern: "^#[0-9a-fA-F]{6}$" }, 6), minItems: 2 },
          background: { type: "string", pattern: "^#[0-9a-fA-F]{6}$" },
          text: { type: "string", pattern: "^#[0-9a-fA-F]{6}$" },
          behavior: ids(palette.behaviors),
          speed: num(0, 1),
          shift: num(0, 1),
          monochrome: { type: "boolean" },
          contrast: { enum: ["normal", "high"] },
        }),
        mappings: list({ $ref: "#/$defs/Mapping" }, LIMITS.mappings),
        graph: object({
          nodes: list({ ...object({ id, type: { enum: nodes.map((n) => n.type) }, x: { type: "number" }, y: { type: "number" }, params: { type: "object" } }, ["id", "type"]), allOf: byType(nodes.map((n) => ({ ...n, params: n.params }))) }, LIMITS.nodes),
          edges: list(object({ from: str(90, { description: "<node>.<output>" }), to: str(90, { description: "<node>.<input>" }) }, ["from", "to"]), LIMITS.edges),
        }),
        transition: object({ type: ids(transitions), duration: num(0, 10) }),
        ...common(catalog.scene),
      }),
      Layer: {
        ...object(
          {
            id,
            type: { enum: layers.map((l) => l.type) },
            name: str(LIMITS.label),
            blend: ids(blends),
            transform: object(common(catalog.transform)),
            mask: object({ type: ids(masks), layer: id, size: num(0, 2), feather: num(0, 1), invert: { type: "boolean" } }, ["type"]),
            params: { type: "object" },
            effects: list({ $ref: "#/$defs/Effect" }, LIMITS.layer_effects),
            ...common(catalog.layer),
          },
          ["id", "type"],
        ),
        allOf: byType(layers),
      },
      Effect: { ...object({ type: { enum: effects.map((e) => e.type) }, enabled: { type: "boolean", default: true }, params: { type: "object" } }, ["type"]), allOf: byType(effects) },
      Mapping: object(
        {
          id,
          enabled: { type: "boolean", default: true },
          source: ids(sources),
          band: { $ref: "#/$defs/Band" },
          target: str(120, { description: "layers.<id>.params.<key>, layers.<id>.opacity, layers.<id>.transform.<key>, layers.<id>.effects.<n>.<key>, effects.<n>.<key>, camera.<key>, palette.shift, scene.speed" }),
          mode: { enum: ["set", "add", "multiply"], default: "set" },
          min: { type: "number", description: "The target's value at silence" },
          max: { type: "number", description: "The target's value at full level" },
          sensitivity: num(0, 4, 1),
          threshold: num(0, 0.95, 0),
          invert: { type: "boolean", default: false },
          curve: ids(curves),
          attack: num(0, 10_000, 80, { description: "Milliseconds" }),
          release: num(0, 10_000, 300, { description: "Milliseconds" }),
        },
        ["source", "target"],
      ),
      Control: object(
        {
          id,
          label: str(LIMITS.label),
          help: str(300),
          type: { enum: ["number", "boolean", "choice", "color", "gradient", "text", "image"] },
          targets: { ...list(object({ path: str(120), min: { type: "number" }, max: { type: "number" } }, ["path"]), LIMITS.control_targets), minItems: 1 },
          default: {},
        },
        ["id", "label", "targets"],
      ),
    },
  };
}

/** Every file with its content, by its path from the repository's root. */
export async function exportedFiles(): Promise<Record<string, string>> {
  const builtin = await builtinPresets();
  const catalog = buildCatalog(builtin);
  const text = (value: unknown) => `${JSON.stringify(value, null, 2)}\n`;
  return {
    "server/sonara/services/visualizer/catalog.json": text(catalog),
    "server/sonara/services/visualizer/builtin.json": text(builtin),
    "docs/visualizer-preset-schema-v1.json": text(presetSchema(catalog)),
  };
}

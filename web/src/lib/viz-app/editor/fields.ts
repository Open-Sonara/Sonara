/**
 * Sonara Visualizer (Phase 44), editor: where the server's refusals belong. A 422 names paths of the document that was sent
 * (`document.scene.layers.0.params.size`); the editor's fields go by the paths mappings use (`layers.bars.params.size`), and
 * lists by ids. This turns one into the other, so each sentence stands next to the field it is about.
 * Not desktop-synced; no `next/*` imports.
 */
import type { PresetDocument } from "@/lib/visualizer/scene/types";

export interface Placed {
  /** The editor's place: a parameter path, `layers.<id>` (the layer as a whole), `layers.<id>.mask`, `mapping:<id>`,
   *  `control:<id>`, `node:<id>`, `graph`, `meta.<key>`, `accessibility`, `transition`, `palette`, or `document`. */
  at: string;
  /** Which tab shows it. */
  tab: "simple" | "layers" | "react" | "nodes" | "controls" | "details";
  /** The layer it belongs to, to select it. */
  layer?: string;
  messages: string[];
}

/** One server path → the editor's place, against the document that was sent. */
export function place(raw: string, doc: PresetDocument): Omit<Placed, "messages"> {
  const p = raw.replace(/^document\.?/, "").split(".").filter(Boolean);
  if (p[0] === "meta" || ["name", "description", "author", "license", "category", "tags"].includes(p[0] ?? "")) return { at: `meta.${p[0] === "meta" ? (p[1] ?? "name") : p[0]}`, tab: "details" };
  if (p[0] === "accessibility") return { at: "accessibility", tab: "details" };
  if (p[0] === "controls") {
    const control = doc.controls[Number(p[1])];
    return control ? { at: `control:${control.id}`, tab: "controls" } : { at: "controls", tab: "controls" };
  }
  if (p[0] !== "scene") return { at: "document", tab: "details" };
  const s = p.slice(1);
  if (s[0] === "layers") {
    const layer = doc.scene.layers[Number(s[1])];
    if (!layer) return { at: "layers", tab: "layers" };
    const base = `layers.${layer.id}`;
    const on = { tab: "layers" as const, layer: layer.id };
    if (s[2] === "params" && s[3]) return { at: `${base}.params.${s[3]}`, ...on };
    if ((s[2] === "opacity" || s[2] === "visible") && s.length === 3) return { at: `${base}.${s[2]}`, ...on };
    if (s[2] === "transform" && s[3]) return { at: `${base}.transform.${s[3]}`, ...on };
    if (s[2] === "effects" && s[3] !== undefined && s[4] === "params" && s[5]) return { at: `${base}.effects.${s[3]}.${s[5]}`, ...on };
    if (s[2] === "mask") return { at: `${base}.mask`, ...on };
    return { at: base, ...on };
  }
  if (s[0] === "effects" && s[1] !== undefined) return s[2] === "params" && s[3] ? { at: `effects.${s[1]}.${s[3]}`, tab: "layers", layer: "scene" } : { at: `effects.${s[1]}`, tab: "layers", layer: "scene" };
  if (s[0] === "mappings") {
    const mapping = doc.scene.mappings[Number(s[1])];
    return { at: mapping ? `mapping:${mapping.id}` : "mappings", tab: "react" };
  }
  if (s[0] === "graph") {
    const node = s[1] === "nodes" ? doc.scene.graph?.nodes[Number(s[2])] : undefined;
    return { at: node ? `node:${node.id}` : "graph", tab: "nodes" };
  }
  if (s[0] === "background") return { at: "background.color", tab: "simple" };
  if (s[0] === "speed") return { at: "scene.speed", tab: "simple" };
  if (s[0] === "palette") return s[1] === "shift" || s[1] === "speed" ? { at: `palette.${s[1]}`, tab: "simple" } : { at: "palette", tab: "simple" };
  if (s[0] === "camera" && s[1]) return { at: `camera.${s[1]}`, tab: "layers", layer: "scene" };
  if (s[0] === "transition") return { at: "transition", tab: "layers", layer: "scene" };
  return { at: "document", tab: "details" };
}

/** Every refusal, placed; several paths that land on one place are one entry. */
export function placeAll(fields: Readonly<Record<string, readonly string[]>>, doc: PresetDocument): Placed[] {
  const out = new Map<string, Placed>();
  for (const [raw, messages] of Object.entries(fields)) {
    const where = place(raw, doc);
    const entry = out.get(where.at) ?? { ...where, messages: [] };
    for (const m of messages) if (!entry.messages.includes(m)) entry.messages.push(m);
    out.set(where.at, entry);
  }
  return [...out.values()];
}

/** The sentences for one place, or none. */
export function problemsAt(placed: readonly Placed[] | null, at: string): string[] {
  return placed?.find((p) => p.at === at)?.messages ?? [];
}

/** A sentence for people from a list of the server's (they are parts: "must be 0 to 1"). */
export function sentence(messages: readonly string[]): string {
  const text = messages.join("; ");
  return text ? `${text.charAt(0).toUpperCase()}${text.slice(1)}${/[.!?]$/.test(text) ? "" : "."}` : "";
}

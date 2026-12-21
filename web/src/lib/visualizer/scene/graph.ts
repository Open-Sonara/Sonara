/**
 * The node graph: checked once (ports, types, circles, limits), put in order, and run once per frame without
 * allocating. Pure values: no text, no code, no loops.
 */
import type { AnalysisFrame } from "../analysis/frame";
import type { AnalysisNeeds } from "../analysis/sources/types";
import type { Rgba } from "./color";
import { LIMITS } from "./limits";
import type { LiveScene, Slot } from "./live";
import { combine } from "./mapping";
import { nodeByType, type NodeDefinition, type NodeRun } from "./nodes";
import type { PaletteState } from "./palette";
import { ParamReader } from "./params";
import { mergeNeeds } from "./sources";
import type { Graph, GraphEdge, GraphNode, Mapping } from "./types";

export interface GraphProblem {
  /** A node's or an edge's place: "nodes.3", "edges.0". */
  path: string;
  code: "unknown_node" | "unknown_port" | "types_differ" | "second_input" | "circle" | "limit" | "duplicate";
  message: string;
}

/** "bass.value" → ["bass", "value"] */
export function portOf(ref: string): [node: string, port: string] {
  const i = ref.indexOf(".");
  return i < 0 ? [ref, ""] : [ref.slice(0, i), ref.slice(i + 1)];
}

/** Which edges can stay, in the order given; the first of two edges into one input wins, and an edge that closes a circle goes. */
export function checkGraph(graph: Graph): { edges: GraphEdge[]; problems: GraphProblem[] } {
  const problems: GraphProblem[] = [];
  const nodes = new Map<string, NodeDefinition>();
  graph.nodes.forEach((node, i) => {
    const definition = nodeByType(node.type);
    if (!definition) problems.push({ path: `nodes.${i}`, code: "unknown_node", message: `There is no node “${node.type}”.` });
    else if (nodes.has(node.id)) problems.push({ path: `nodes.${i}`, code: "duplicate", message: `The name “${node.id}” is used twice.` });
    else nodes.set(node.id, definition);
  });
  const edges: GraphEdge[] = [];
  const taken = new Set<string>();
  const next = new Map<string, string[]>();
  const reaches = (from: string, to: string): boolean => {
    const stack = [from];
    const seen = new Set<string>();
    while (stack.length) {
      const id = stack.pop()!;
      if (id === to) return true;
      if (seen.has(id)) continue;
      seen.add(id);
      stack.push(...(next.get(id) ?? []));
    }
    return false;
  };
  graph.edges.forEach((edge, i) => {
    const say = (code: GraphProblem["code"], message: string) => void problems.push({ path: `edges.${i}`, code, message });
    if (edges.length >= LIMITS.edges) return say("limit", `There are more than ${LIMITS.edges} connections.`);
    const [a, output] = portOf(edge.from);
    const [b, input] = portOf(edge.to);
    const from = nodes.get(a)?.outputs.find((p) => p.id === output);
    const to = nodes.get(b)?.inputs.find((p) => p.id === input);
    if (!from || !to) return say("unknown_port", `The connection ${edge.from} → ${edge.to} leads nowhere.`);
    if (from.type !== to.type) return say("types_differ", `${edge.from} gives a ${from.type}, ${edge.to} takes a ${to.type}.`);
    if (taken.has(edge.to)) return say("second_input", `${edge.to} already has a connection.`);
    if (reaches(b, a)) return say("circle", `The connection ${edge.from} → ${edge.to} closes a circle.`);
    taken.add(edge.to);
    next.set(a, [...(next.get(a) ?? []), b]);
    edges.push(edge);
  });
  return { edges, problems };
}

/** Nodes so that each comes after everything it reads (the order of the document otherwise). */
export function orderOf(graph: Graph): GraphNode[] {
  const waiting = new Map(graph.nodes.map((n) => [n.id, 0]));
  for (const edge of graph.edges) {
    const to = portOf(edge.to)[0];
    waiting.set(to, (waiting.get(to) ?? 0) + 1);
  }
  const ready = graph.nodes.filter((n) => waiting.get(n.id) === 0);
  const out: GraphNode[] = [];
  while (ready.length) {
    const node = ready.shift()!;
    out.push(node);
    for (const edge of graph.edges) {
      if (portOf(edge.from)[0] !== node.id) continue;
      const to = portOf(edge.to)[0];
      const left = waiting.get(to)! - 1;
      waiting.set(to, left);
      if (left === 0) ready.push(graph.nodes.find((n) => n.id === to)!);
    }
  }
  return out;
}

/** Four numbers per port: a number or a trigger uses the first, a color all. */
const WIDTH = 4;

class Runner implements NodeRun {
  frame!: AnalysisFrame;
  dt = 0;
  time = 0;
  readonly state: Float64Array;
  /** Where each input is read among the values, −1 = not connected. */
  readonly inputs: Int32Array;
  /** For unconnected inputs: the parameter of the same key, else a number. */
  private readonly keys: (string | null)[];
  private readonly defaults: number[];

  constructor(
    private readonly values: Float32Array,
    readonly p: ParamReader,
    readonly palette: PaletteState,
    definition: NodeDefinition,
    /** Where this node's outputs start. */
    private readonly at: number,
  ) {
    this.state = new Float64Array(definition.state ?? 0);
    this.inputs = new Int32Array(definition.inputs.length).fill(-1);
    this.keys = definition.inputs.map((port) => (p.has(port.id) ? port.id : null));
    this.defaults = definition.inputs.map((port) => port.default ?? 0);
  }

  num(input: number): number {
    const at = this.inputs[input];
    if (at >= 0) return this.values[at];
    const key = this.keys[input];
    return key ? this.p.num(key) : this.defaults[input];
  }
  on(input: number): boolean {
    const at = this.inputs[input];
    return at >= 0 && this.values[at] > 0;
  }
  color(input: number, out: Rgba): Rgba {
    const at = this.inputs[input];
    if (at < 0) return this.palette.ring(0, out);
    for (let i = 0; i < 4; i += 1) out[i] = this.values[at + i];
    return out;
  }
  out(output: number, value: number): void {
    // NaN becomes 0, and nothing grows without bound.
    this.values[this.at + output * WIDTH] = value === value ? Math.max(-1e6, Math.min(1e6, value)) : 0;
  }
  fire(output: number, on: boolean): void {
    this.values[this.at + output * WIDTH] = on ? 1 : 0;
  }
  outColor(output: number, rgba: Rgba): void {
    const at = this.at + output * WIDTH;
    for (let i = 0; i < 4; i += 1) this.values[at + i] = rgba[i];
  }
}

interface Step {
  definition: NodeDefinition;
  run: Runner;
  /** For output nodes. */
  slot: Slot | null;
  range: Pick<Mapping, "mode" | "min" | "max">;
}

export class GraphProgram {
  readonly needs: AnalysisNeeds = {};
  private readonly steps: Step[] = [];
  private readonly values: Float32Array;
  private readonly places = new Map<string, number>();
  private readonly rgba = new Float32Array(4);

  /** `graph` has been normalized. `scene` gives the slots of output nodes; without it only values are computed. */
  constructor(graph: Graph, palette: PaletteState, scene: LiveScene | null) {
    const { edges } = checkGraph(graph);
    const ordered = orderOf({ nodes: graph.nodes, edges }).filter((n) => nodeByType(n.type));
    let size = 0;
    const starts = ordered.map((node) => {
      const start = size;
      nodeByType(node.type)!.outputs.forEach((port, i) => this.places.set(`${node.id}.${port.id}`, start + i * WIDTH));
      size += nodeByType(node.type)!.outputs.length * WIDTH;
      return start;
    });
    this.values = new Float32Array(size);
    ordered.forEach((node, i) => {
      const definition = nodeByType(node.type)!;
      const run = new Runner(this.values, new ParamReader(definition.params, node.params, palette), palette, definition, starts[i]);
      definition.inputs.forEach((port, k) => {
        const edge = edges.find((e) => e.to === `${node.id}.${port.id}`);
        if (edge) run.inputs[k] = this.places.get(edge.from) ?? -1;
      });
      if (definition.needs) mergeNeeds(this.needs, definition.needs(node.params));
      const slot = definition.group === "output" && scene && run.inputs[0] >= 0 ? scene.slot(node.params.target as string) : null;
      const fits = slot && (node.type === "output_color" ? slot.spec.type === "color" : slot.spec.animatable);
      const { mode, min, max } = node.params as unknown as Step["range"];
      this.steps.push({ definition, run, slot: fits ? slot : null, range: { mode, min, max } });
    });
  }

  /** What it writes every frame. */
  get slots(): Slot[] {
    return this.steps.flatMap((s) => (s.slot ? [s.slot] : []));
  }

  run(frame: AnalysisFrame, dt: number, time: number): void {
    for (let i = 0; i < this.steps.length; i += 1) {
      const { definition, run, slot, range } = this.steps[i];
      run.frame = frame;
      run.dt = dt;
      run.time = time;
      definition.run(run);
      if (!slot) continue;
      if (definition.type === "output_color") slot.reader.writeColor(slot.key, run.color(0, this.rgba));
      else {
        const now = slot.reader.values()[slot.key];
        slot.reader.write(slot.key, combine(range, typeof now === "number" ? now : 0, run.num(0)));
      }
    }
  }

  /** What an output shows now, for the editor ("bass.value"). */
  value(port: string): number | null {
    const at = this.places.get(port);
    return at === undefined ? null : this.values[at];
  }
  color(port: string): Float32Array | null {
    const at = this.places.get(port);
    return at === undefined ? null : this.values.subarray(at, at + 4);
  }
}

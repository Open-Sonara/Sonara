/**
 * The nodes of the graph editor: small functions from values to values, run once per frame in order. An input without a
 * connection takes the parameter of the same key, if there is one, else its default. Add a node: write its entry in
 * NODES; the catalog, the checks and the editor follow.
 */
import { glide } from "../analysis/features";
import type { AnalysisFrame } from "../analysis/frame";
import type { AnalysisNeeds } from "../analysis/sources/types";
import type { Rgba } from "./color";
import { fromOklab, toOklab } from "./color";
import { CURVES, curve } from "./curves";
import type { PaletteState } from "./palette";
import type { ParamReader } from "./params";
import { band, boolean, choice, color, gradient, number, text, type ParamList, type ParamValues } from "./schema";
import { addNeeds, sourceById, SOURCES } from "./sources";

export type PortType = "number" | "trigger" | "color";

export interface Port {
  id: string;
  label: string;
  type: PortType;
  /** What it is without a connection (numbers). */
  default?: number;
}

/** What a node may touch while it runs. */
export interface NodeRun {
  readonly p: ParamReader;
  readonly frame: AnalysisFrame;
  readonly dt: number;
  /** Visual seconds. */
  readonly time: number;
  readonly palette: PaletteState;
  /** Kept between frames, `state` numbers of it, zero at the start. */
  readonly state: Float64Array;
  num(input: number): number;
  /** A trigger input: true for one frame. */
  on(input: number): boolean;
  color(input: number, out: Rgba): Rgba;
  out(output: number, value: number): void;
  fire(output: number, on: boolean): void;
  outColor(output: number, rgba: Rgba): void;
}

export interface NodeDefinition {
  type: string;
  label: string;
  group: "sound" | "time" | "math" | "shape" | "color" | "output";
  help?: string;
  inputs: readonly Port[];
  outputs: readonly Port[];
  params: ParamList;
  /** Its output jumps (beats, thresholds): counts for the flashing floor. */
  event?: boolean;
  state?: number;
  needs?(params: ParamValues): AnalysisNeeds;
  run(node: NodeRun): void;
}

const inp = (id: string, label: string, fallback = 0): Port => ({ id, label, type: "number", default: fallback });
const out = (id: string, label: string): Port => ({ id, label, type: "number" });
const trig = (id: string, label: string): Port => ({ id, label, type: "trigger" });
const col = (id: string, label: string): Port => ({ id, label, type: "color" });
const val = out("value", "Value");
const FREE = { animatable: false } as const;
const free = <K extends string>(key: K, label: string, fallback: number) => number(key, label, fallback, -1000, 1000, { step: 0.01, ...FREE });
const ms = <K extends string>(key: K, label: string, fallback: number) => number(key, label, fallback, 0, 5000, { unit: "ms", step: 10, ...FREE });
const unit = (x: number) => (x > 0 ? (x < 1 ? x : 1) : 0);

function lattice(n: number, seed: number): number {
  let h = Math.imul((n | 0) ^ (seed * 7919), 0x27d4eb2d);
  h ^= h >>> 15;
  h = Math.imul(h, 0x85ebca6b);
  h ^= h >>> 13;
  return (h >>> 0) / 4294967295;
}

/** Smooth noise, 0–1, that changes about once per unit of `x`. */
export function valueNoise(x: number, seed: number): number {
  const i = Math.floor(x);
  const f = x - i;
  const u = f * f * f * (f * (f * 6 - 15) + 10);
  const a = lattice(i, seed);
  return a + (lattice(i + 1, seed) - a) * u;
}

function calculate(op: string, a: number, b: number): number {
  switch (op) {
    case "add":
      return a + b;
    case "subtract":
      return a - b;
    case "divide":
      return Math.abs(b) < 1e-6 ? 0 : a / b;
    case "min":
      return Math.min(a, b);
    case "max":
      return Math.max(a, b);
    case "power":
      return Math.pow(Math.max(0, a), Math.max(-8, Math.min(8, b)));
    case "modulo":
      return Math.abs(b) < 1e-6 ? 0 : ((a % b) + b) % b;
    case "average":
      return (a + b) / 2;
    case "difference":
      return Math.abs(a - b);
    default:
      return a * b;
  }
}

function wave(shape: string, x: number): number {
  switch (shape) {
    case "triangle":
      return 1 - Math.abs(2 * x - 1);
    case "saw":
      return x;
    case "square":
      return x < 0.5 ? 1 : 0;
    default:
      return 0.5 - 0.5 * Math.cos(2 * Math.PI * x);
  }
}

const LEVELS = Object.fromEntries(SOURCES.filter((s) => s.id !== "band").map((s) => [s.id, s.label]));
const moment = { time: 0, band: undefined as { from: number; to: number } | undefined };
const colorA = new Float32Array(4);
const colorB = new Float32Array(4);
const labA = new Float32Array(3);
const labB = new Float32Array(3);

const SOUND: NodeDefinition[] = [
  {
    type: "source",
    label: "Sound",
    group: "sound",
    help: "One number about the music",
    inputs: [],
    outputs: [val],
    params: [choice("source", "What", "bass", LEVELS)],
    needs: (p) => addNeeds({}, sourceById(p.source as string)?.needs ?? []),
    run(n) {
      moment.time = n.time;
      moment.band = undefined;
      n.out(0, sourceById(n.p.str("source"))?.read(n.frame, moment) ?? 0);
    },
  },
  {
    type: "band",
    label: "Frequency range",
    group: "sound",
    inputs: [],
    outputs: [val],
    params: [band("range", "Range", 60, 120)],
    needs: () => ({ spectrum: true, levels: true }),
    run(n) {
      moment.time = n.time;
      moment.band = n.p.band("range");
      n.out(0, sourceById("band")!.read(n.frame, moment));
    },
  },
  {
    type: "beat",
    label: "Beat",
    group: "sound",
    help: "Estimated from the music",
    inputs: [],
    outputs: [trig("beat", "Beat"), out("pulse", "Pulse"), out("phase", "Between beats")],
    params: [],
    event: true,
    needs: () => ({ tempo: true }),
    run(n) {
      n.fire(0, n.frame.beat);
      n.out(1, n.frame.beatPulse);
      n.out(2, n.frame.beatPhase);
    },
  },
  {
    type: "onset",
    label: "New note or drum",
    group: "sound",
    help: "Estimated from the music",
    inputs: [],
    outputs: [trig("onset", "Onset"), out("pulse", "Pulse")],
    params: [],
    event: true,
    needs: () => ({ tempo: true }),
    run(n) {
      n.fire(0, n.frame.onset);
      n.out(1, n.frame.onsetPulse);
    },
  },
];

const TIME: NodeDefinition[] = [
  {
    type: "time",
    label: "Time",
    group: "time",
    inputs: [],
    outputs: [out("seconds", "Seconds"), out("cycle", "0 to 1, again and again")],
    params: [number("speed", "Speed", 1, 0, 10, FREE), number("period", "Seconds per round", 8, 0.5, 600, { step: 0.5, unit: "s", ...FREE })],
    run(n) {
      const t = n.time * n.p.num("speed");
      const period = n.p.num("period");
      n.out(0, t);
      n.out(1, (t % period) / period);
    },
  },
  {
    type: "oscillator",
    label: "Oscillator",
    group: "time",
    help: "At most twice a second: faster would flash",
    inputs: [inp("rate", "Per second", 0.25)],
    outputs: [val],
    params: [
      choice("shape", "Shape", "sine", { sine: "Sine", triangle: "Triangle", saw: "Rising", square: "On and off" }),
      number("rate", "Per second", 0.25, 0, 2, FREE),
      number("offset", "Start", 0, 0, 1, FREE),
    ],
    state: 1,
    run(n) {
      n.state[0] = (n.state[0] + n.dt * Math.max(0, Math.min(2, n.num(0)))) % 1;
      n.out(0, wave(n.p.str("shape"), (n.state[0] + n.p.num("offset")) % 1));
    },
  },
  {
    type: "noise",
    label: "Wandering",
    group: "time",
    help: "A value that drifts without a pattern",
    inputs: [],
    outputs: [val],
    params: [number("speed", "Speed", 0.5, 0, 5, FREE), number("seed", "Variant", 1, 1, 100, { step: 1, ...FREE })],
    run(n) {
      n.out(0, valueNoise(n.time * n.p.num("speed"), Math.round(n.p.num("seed"))));
    },
  },
];

const MATH: NodeDefinition[] = [
  {
    type: "math",
    label: "Math",
    group: "math",
    inputs: [inp("a", "A"), inp("b", "B", 1)],
    outputs: [val],
    params: [
      choice("op", "Operation", "multiply", {
        add: "A + B",
        subtract: "A − B",
        multiply: "A × B",
        divide: "A ÷ B",
        min: "The smaller",
        max: "The larger",
        power: "A to the power of B",
        modulo: "Rest of A ÷ B",
        average: "Average",
        difference: "Distance",
      }),
      free("a", "A", 0),
      free("b", "B", 1),
    ],
    run(n) {
      n.out(0, calculate(n.p.str("op"), n.num(0), n.num(1)));
    },
  },
  {
    type: "mix",
    label: "Mix",
    group: "math",
    inputs: [inp("a", "A"), inp("b", "B", 1), inp("amount", "Amount", 0.5)],
    outputs: [val],
    params: [free("a", "A", 0), free("b", "B", 1), number("amount", "Amount", 0.5, 0, 1, FREE)],
    run(n) {
      n.out(0, n.num(0) + (n.num(1) - n.num(0)) * unit(n.num(2)));
    },
  },
  {
    type: "clamp",
    label: "Limit",
    group: "math",
    inputs: [inp("value", "Value")],
    outputs: [val],
    params: [free("min", "At least", 0), free("max", "At most", 1)],
    run(n) {
      const lo = Math.min(n.p.num("min"), n.p.num("max"));
      const hi = Math.max(n.p.num("min"), n.p.num("max"));
      n.out(0, Math.max(lo, Math.min(hi, n.num(0))));
    },
  },
  {
    type: "remap",
    label: "Change range",
    group: "math",
    inputs: [inp("value", "Value")],
    outputs: [val],
    params: [free("in_min", "From", 0), free("in_max", "to", 1), free("out_min", "becomes", 0), free("out_max", "to", 1), boolean("limit", "Stay inside", true)],
    run(n) {
      const a = n.p.num("in_min");
      const b = n.p.num("in_max");
      let t = Math.abs(b - a) < 1e-9 ? 0 : (n.num(0) - a) / (b - a);
      if (n.p.bool("limit")) t = unit(t);
      n.out(0, n.p.num("out_min") + (n.p.num("out_max") - n.p.num("out_min")) * t);
    },
  },
  {
    type: "switch",
    label: "Switch",
    group: "math",
    help: "B while the first input is above one half",
    inputs: [inp("condition", "When"), inp("a", "A"), inp("b", "B", 1)],
    outputs: [val],
    params: [free("a", "A", 0), free("b", "B", 1)],
    event: true,
    run(n) {
      n.out(0, n.num(0) > 0.5 ? n.num(2) : n.num(1));
    },
  },
];

const SHAPE: NodeDefinition[] = [
  {
    type: "smooth",
    label: "Smooth",
    group: "shape",
    inputs: [inp("value", "Value")],
    outputs: [val],
    params: [ms("attack", "Up", 120), ms("release", "Down", 400)],
    state: 2,
    run(n) {
      const x = n.num(0);
      if (!n.state[1]) {
        n.state[1] = 1;
        n.state[0] = x;
      }
      n.state[0] += (x - n.state[0]) * glide(n.dt, n.p.num(x > n.state[0] ? "attack" : "release") / 2200);
      n.out(0, n.state[0]);
    },
  },
  {
    type: "threshold",
    label: "Threshold",
    group: "shape",
    inputs: [inp("value", "Value")],
    outputs: [trig("rise", "Goes above"), out("gate", "Is above")],
    params: [number("level", "Level", 0.6, 0, 1, FREE), number("gap", "Has to fall by", 0.1, 0, 0.5, { advanced: true, ...FREE })],
    event: true,
    state: 1,
    run(n) {
      const was = n.state[0] === 1;
      const is = n.num(0) > n.p.num("level") - (was ? n.p.num("gap") : 0);
      n.state[0] = is ? 1 : 0;
      n.fire(0, is && !was);
      n.out(1, is ? 1 : 0);
    },
  },
  {
    type: "trigger",
    label: "Envelope",
    group: "shape",
    help: "Each trigger: up, hold, down",
    inputs: [trig("trigger", "Trigger")],
    outputs: [val],
    params: [ms("attack", "Up", 60), ms("hold", "Hold", 0), ms("release", "Down", 400)],
    event: true,
    state: 2,
    run(n) {
      // state: the level, and the seconds left until it falls
      const attack = n.p.num("attack") / 1000;
      if (n.on(0)) n.state[1] = attack + n.p.num("hold") / 1000 + 1e-3;
      if (n.state[1] > 0) {
        n.state[1] -= n.dt;
        n.state[0] += (1 - n.state[0]) * glide(n.dt, attack / 2.2);
      } else n.state[0] -= n.state[0] * glide(n.dt, n.p.num("release") / 2200);
      n.out(0, n.state[0]);
    },
  },
  {
    type: "counter",
    label: "Counter",
    group: "shape",
    help: "Counts triggers from 0 and starts over",
    inputs: [trig("trigger", "Trigger")],
    outputs: [out("count", "Count"), out("part", "0 to 1")],
    params: [number("steps", "Steps", 4, 2, 64, { step: 1, ...FREE })],
    event: true,
    state: 1,
    run(n) {
      const steps = Math.round(n.p.num("steps"));
      if (n.on(0)) n.state[0] = (n.state[0] + 1) % steps;
      n.out(0, n.state[0]);
      n.out(1, n.state[0] / (steps - 1));
    },
  },
  {
    type: "curve",
    label: "Curve",
    group: "shape",
    inputs: [inp("value", "Value")],
    outputs: [val],
    params: [choice("curve", "Curve", "ease", Object.fromEntries(CURVES.map((c) => [c.id, c.label])))],
    run(n) {
      n.out(0, curve(n.p.str("curve"), unit(n.num(0))));
    },
  },
];

const COLOR: NodeDefinition[] = [
  {
    type: "color",
    label: "Color",
    group: "color",
    inputs: [],
    outputs: [col("color", "Color")],
    params: [color("color", "Color", "palette:0")],
    run(n) {
      n.outColor(0, n.p.color("color"));
    },
  },
  {
    type: "gradient",
    label: "From a gradient",
    group: "color",
    inputs: [inp("place", "Place", 0.5)],
    outputs: [col("color", "Color")],
    params: [gradient("colors", "Gradient", ["palette:0", "palette:1", "palette:2"]), number("place", "Place", 0.5, 0, 1, FREE)],
    run(n) {
      n.outColor(0, n.p.gradient("colors").at(unit(n.num(0)), colorA));
    },
  },
  {
    type: "palette",
    label: "From the palette",
    group: "color",
    inputs: [inp("place", "Place")],
    outputs: [col("color", "Color")],
    params: [number("place", "Place", 0, 0, 1, FREE)],
    run(n) {
      n.outColor(0, n.palette.ring(n.num(0), colorA));
    },
  },
  {
    type: "mix_color",
    label: "Mix colors",
    group: "color",
    inputs: [col("a", "A"), col("b", "B"), inp("amount", "Amount", 0.5)],
    outputs: [col("color", "Color")],
    params: [number("amount", "Amount", 0.5, 0, 1, FREE)],
    run(n) {
      const t = unit(n.num(2));
      n.color(0, colorA);
      n.color(1, colorB);
      toOklab(colorA[0], colorA[1], colorA[2], labA);
      toOklab(colorB[0], colorB[1], colorB[2], labB);
      for (let i = 0; i < 3; i += 1) labA[i] += (labB[i] - labA[i]) * t;
      const alpha = colorA[3] + (colorB[3] - colorA[3]) * t;
      fromOklab(labA[0], labA[1], labA[2], colorA);
      colorA[3] = alpha;
      n.outColor(0, colorA);
    },
  },
];

const OUTPUT: NodeDefinition[] = [
  {
    type: "output",
    label: "Moves",
    group: "output",
    help: "0 to 1 becomes the range below. Editors show it as an input of the layer it moves",
    inputs: [inp("value", "Value")],
    outputs: [],
    params: [
      text("target", "What", ""),
      choice("mode", "How", "set", { set: "Is the value", add: "Is added", multiply: "Multiplies it" }),
      number("min", "At 0", 0, -10_000, 10_000, { step: 0.01, ...FREE }),
      number("max", "At 1", 1, -10_000, 10_000, { step: 0.01, ...FREE }),
    ],
    run: () => undefined,
  },
  {
    type: "output_color",
    label: "Colors",
    group: "output",
    inputs: [col("color", "Color")],
    outputs: [],
    params: [text("target", "What", "")],
    run: () => undefined,
  },
];

export const NODES: readonly NodeDefinition[] = [...SOUND, ...TIME, ...MATH, ...SHAPE, ...COLOR, ...OUTPUT];

const BY_TYPE = new Map(NODES.map((n) => [n.type, n]));

export function nodeByType(type: string): NodeDefinition | null {
  return BY_TYPE.get(type) ?? null;
}

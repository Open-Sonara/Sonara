import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { EqBand } from "@/lib/api/types";
import { EqStage, GLIDE_S, SWAP_S } from "./eq-graph";

/** Just enough of Web Audio to watch what a stage builds, connects and schedules. */
class FakeParam {
  value: number;
  events: [string, ...number[]][] = [];
  constructor(value = 0) {
    this.value = value;
  }
  setTargetAtTime(target: number, at: number, constant: number) {
    this.events.push(["target", target, at, constant]);
  }
  setValueAtTime(value: number, at: number) {
    this.events.push(["set", value, at]);
  }
  linearRampToValueAtTime(value: number, at: number) {
    this.events.push(["ramp", value, at]);
  }
  cancelScheduledValues(at: number) {
    this.events.push(["cancel", at]);
  }
}

class FakeNode {
  outputs = new Set<FakeNode>();
  constructor(readonly kind: string) {}
  connect(node: FakeNode) {
    this.outputs.add(node);
    return node;
  }
  disconnect(node?: FakeNode) {
    if (node) this.outputs.delete(node);
    else this.outputs.clear();
  }
}

class FakeGain extends FakeNode {
  gain = new FakeParam(1);
  constructor() {
    super("gain");
  }
}

class FakeBiquad extends FakeNode {
  type = "lowpass";
  frequency = new FakeParam(350);
  Q = new FakeParam(1);
  gain = new FakeParam(0);
  constructor() {
    super("biquad");
  }
}

class FakeContext {
  state = "running";
  currentTime = 12;
  sampleRate = 48_000;
  createGain() {
    return new FakeGain();
  }
  createBiquadFilter() {
    return new FakeBiquad();
  }
}

const peak = (freq: number, gain: number, q = 1): EqBand => ({ type: "peaking", freq, gain, q, enabled: true });

/** The nodes from the stage's input to its output, in order. */
function path(stage: EqStage): FakeNode[] {
  const input = stage.input as unknown as FakeNode;
  const output = stage.output as unknown as FakeNode;
  const live = [...input.outputs].map((pre) => {
    const nodes: FakeNode[] = [pre];
    let node = pre;
    while (node !== output && node.outputs.size > 0) {
      node = [...node.outputs][0];
      nodes.push(node);
    }
    return nodes;
  });
  return live[live.length - 1] ?? [];
}

let ctx: FakeContext;
beforeEach(() => {
  vi.useFakeTimers();
  ctx = new FakeContext();
});
afterEach(() => {
  vi.useRealTimers();
});

describe("an EQ stage", () => {
  it("passes sound through until it gets a chain, then builds preamp → filters → output", () => {
    const stage = new EqStage(ctx as unknown as BaseAudioContext);
    expect(path(stage).map((n) => n.kind)).toEqual(["gain", "gain", "gain"]);
    stage.setChain({ bands: [peak(100, 3), { type: "lowpass", freq: 9000, gain: 0, q: Math.SQRT1_2, enabled: true }, { ...peak(1000, 6), enabled: false }], preamp_db: -6 }, false);
    const nodes = path(stage);
    expect(nodes.map((n) => n.kind)).toEqual(["gain", "biquad", "biquad", "gain", "gain"]);
    expect(stage.filterCount).toBe(2); // the band that's off isn't built
    const [pre, first, second] = nodes as [FakeGain, FakeBiquad, FakeBiquad];
    expect(pre.gain.value).toBeCloseTo(10 ** (-6 / 20));
    expect([first.type, first.frequency.value, first.gain.value, first.Q.value]).toEqual(["peaking", 100, 3, 1]);
    expect(second.type).toBe("lowpass");
    expect(second.Q.value).toBeCloseTo(-3.01, 2); // pass filters take Q in dB
  });

  it("glides parameter changes when the bands keep their types (no rebuild, no click)", () => {
    const stage = new EqStage(ctx as unknown as BaseAudioContext);
    stage.setChain({ bands: [peak(100, 3)], preamp_db: 0 }, false);
    const before = path(stage);
    stage.setChain({ bands: [peak(150, -2, 2)], preamp_db: -1 }, true);
    const after = path(stage);
    expect(after).toEqual(before);
    const filter = after[1] as FakeBiquad;
    expect(filter.frequency.events).toContainEqual(["target", 150, 12, GLIDE_S]);
    expect(filter.gain.events).toContainEqual(["target", -2, 12, GLIDE_S]);
    expect(filter.Q.events).toContainEqual(["target", 2, 12, GLIDE_S]);
    expect((after[0] as FakeGain).gain.events).toContainEqual(["target", expect.closeTo(10 ** (-1 / 20), 6), 12, GLIDE_S]);
  });

  it("crossfades to a new chain when bands are added, removed or retyped, then lets the old one go", () => {
    const stage = new EqStage(ctx as unknown as BaseAudioContext);
    stage.setChain({ bands: [peak(100, 3)], preamp_db: 0 }, false);
    const old = path(stage);
    stage.setChain({ bands: [peak(100, 3), peak(2000, 1)], preamp_db: 0 }, true);
    const input = stage.input as unknown as FakeNode;
    expect(input.outputs.size).toBe(2); // both chains play during the crossfade
    const next = path(stage);
    expect(next.filter((n) => n.kind === "biquad")).toHaveLength(2);
    const oldOut = old[old.length - 2] as FakeGain;
    const newOut = next[next.length - 2] as FakeGain;
    expect(oldOut.gain.events).toContainEqual(["ramp", 0, 12 + SWAP_S]);
    expect(newOut.gain.events).toContainEqual(["ramp", 1, 12 + SWAP_S]);
    vi.advanceTimersByTime(SWAP_S * 3000 + 1);
    expect(input.outputs.size).toBe(1);
    expect(old[0].outputs.size).toBe(0);
  });

  it("switches at once when the audio context isn't running", () => {
    ctx.state = "suspended";
    const stage = new EqStage(ctx as unknown as BaseAudioContext);
    stage.setChain({ bands: [peak(100, 3)], preamp_db: 0 }, true);
    expect((stage.input as unknown as FakeNode).outputs.size).toBe(1);
    stage.setChain(null, true);
    expect(path(stage).map((n) => n.kind)).toEqual(["gain", "gain", "gain"]);
    stage.dispose();
    expect((stage.input as unknown as FakeNode).outputs.size).toBe(0);
  });
});

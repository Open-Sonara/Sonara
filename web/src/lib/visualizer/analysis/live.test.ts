import { afterEach, describe, expect, it, vi } from "vitest";
import { analysisSource, setAnalysisSource, type AnalysisTap } from "@/lib/player/analysis-tap";
import { AnalysisHub } from "./hub";
import { createLiveSource } from "./sources/live";
import { ManualClock } from "./testing";

/** A Web Audio stand-in that remembers its connections. */
function audio(options: { latency?: number; broken?: boolean } = {}) {
  const connections = new Set<string>();
  const made: string[] = [];
  let count = 0;
  const node = (kind: string, extra: object = {}) => {
    const name = `${kind}${(count += 1)}`;
    made.push(kind);
    return {
      name,
      connect(to: { name: string }, output?: number) {
        connections.add(`${name}${output ?? ""}>${to.name}`);
      },
      disconnect(to?: { name: string }) {
        for (const c of [...connections]) if (c.startsWith(name) && (!to || c.endsWith(`>${to.name}`))) connections.delete(c);
      },
      ...extra,
    };
  };
  const context = {
    sampleRate: 48_000,
    currentTime: 0,
    outputLatency: options.latency ?? 0.04,
    baseLatency: 0.01,
    createGain: () => node("gain"),
    createDelay: () => node("delay", { delayTime: { value: 0, setTargetAtTime: vi.fn(function (this: { value: number }, v: number) { this.value = v; }) } }),
    createChannelSplitter: () => node("splitter"),
    createAnalyser: () => {
      if (options.broken) throw new Error("no analyser");
      return node("analyser", {
        fftSize: 2048,
        smoothingTimeConstant: 0.8,
        getFloatFrequencyData: (out: Float32Array) => out.fill(-30),
        getFloatTimeDomainData: (out: Float32Array) => out.fill(0.25),
      });
    },
  };
  const bus = node("bus");
  return { tap: { context, node: bus } as unknown as AnalysisTap, context, connections, made, bus };
}

afterEach(() => setAnalysisSource(null));

describe("live analysis", () => {
  const setup = (needs = { levels: true, stereo: true, tempo: true, fftSize: 4096 }) => {
    const hub = new AnalysisHub({ clock: new ManualClock(), sources: [createLiveSource()] });
    return { hub, subscribe: () => hub.subscribe(needs) };
  };

  it("hangs a dead end behind the bus while somebody looks, and takes it off again", () => {
    const a = audio();
    setAnalysisSource(a.tap);
    const { hub, subscribe } = setup();
    expect(a.connections.size).toBe(0);
    const subscription = subscribe();
    const chain = [...a.connections].join(" ");
    expect(chain).toMatch(/bus1>gain\d/);
    expect(chain).toMatch(/gain\d>delay\d/);
    expect(chain).toMatch(/splitter\d0>analyser\d/);
    expect(chain).toMatch(/splitter\d1>analyser\d/);
    // Nothing leads back to the player or on to the output.
    expect([...a.connections].filter((c) => c.endsWith("bus1"))).toEqual([]);
    for (let now = 0; now < 300; now += 16) hub.frame(now);
    const frame = hub.frame(300);
    expect(frame.basis).toBe("measured");
    expect(frame.rms).toBeCloseTo(0.25, 5);
    subscription.stop();
    expect(a.connections.size).toBe(0);
  });

  it("copies mono to both sides and smooths nothing itself", () => {
    const a = audio();
    const gains: Record<string, unknown>[] = [];
    const analysers: Record<string, unknown>[] = [];
    const context = a.context as unknown as Record<string, () => Record<string, unknown>>;
    const { createGain, createAnalyser } = context;
    context.createGain = () => gains[gains.push(createGain()) - 1];
    context.createAnalyser = () => analysers[analysers.push(createAnalyser()) - 1];
    setAnalysisSource(a.tap);
    setup().subscribe();
    expect(gains[0]).toMatchObject({ channelCount: 2, channelCountMode: "explicit" });
    expect(analysers.map((n) => n.smoothingTimeConstant)).toEqual([0, 0, 0]);
    expect(analysers.map((n) => n.fftSize)).toEqual([4096, 4096, 1024]);
  });

  it("waits for the first play and follows the graph when it goes away", () => {
    const { hub, subscribe } = setup();
    const seen: (string | null)[] = [];
    hub.onStatus((s) => seen.push(s.source));
    subscribe();
    expect(hub.status().source).toBeNull();
    const a = audio();
    setAnalysisSource(a.tap);
    expect(hub.status().source).toBe("live");
    expect(a.connections.size).toBeGreaterThan(0);
    const b = audio();
    setAnalysisSource(b.tap);
    expect(a.connections.size).toBe(0);
    expect(b.connections.size).toBeGreaterThan(0);
    setAnalysisSource(null, "gone");
    expect(b.connections.size).toBe(0);
    expect(hub.status()).toMatchObject({ source: null, reason: "gone" });
    expect(seen.filter((s, i) => s !== seen[i - 1])).toEqual([null, "live", null]);
  });

  it("delays by the output latency and the device's correction, never below zero", () => {
    const a = audio({ latency: 0.2 });
    setAnalysisSource(a.tap);
    const { hub, subscribe } = setup();
    subscribe();
    expect(hub.status().delayMs).toBeCloseTo(200, 3);
    hub.setOffset(100);
    expect(hub.status()).toMatchObject({ delayClamped: false });
    expect(hub.status().delayMs).toBeCloseTo(300, 3);
    hub.setOffset(-400);
    expect(hub.status()).toMatchObject({ delayMs: 0, delayClamped: true });
  });

  it("gives up with a reason when the browser can't, and leaves the bus alone", () => {
    const a = audio({ broken: true });
    setAnalysisSource(a.tap);
    const { hub, subscribe } = setup();
    expect(() => subscribe()).not.toThrow();
    hub.frame(0);
    expect(hub.frame(16).basis).toBe("none");
    expect(a.connections.size).toBe(0);
    expect(analysisSource()).toBe(a.tap);
  });
});

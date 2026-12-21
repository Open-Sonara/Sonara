import { describe, expect, it } from "vitest";
import { captureSize } from "./capture";
import { backendOrder, isSoftware, suggestedProfile } from "./capabilities";
import { pictureSize, PROFILE_LIST, PROFILES, qualityOf, QualityScaler } from "./quality";
import { cleanSafety, DEFAULT_SAFETY } from "./safety";
import { CAPABLE, MemoryStore } from "./testing";
import { Ticker, type TickerEnv } from "./ticker";
import { Watchdog } from "./watchdog";

describe("quality", () => {
  it("has settings for every profile of the list", () => {
    for (const { id } of PROFILE_LIST) expect(qualityOf(id).maxFps).toBeGreaterThan(0);
    expect(qualityOf("custom", { maxFps: 9999, particles: Number.NaN, fftSize: 3000, effects: 1, antialias: false })).toEqual({ ...PROFILES.balanced, maxFps: 240, fftSize: 2048 * 2, effects: 1, antialias: false });
  });

  it("works out the picture's size", () => {
    const balanced = PROFILES.balanced;
    expect(pictureSize(800, 450, 3, balanced)).toEqual({ width: 1200, height: 675, ratio: 1.5 });
    // Never more pixels than allowed, never more than the graphics card can do, never nothing.
    const wide = pictureSize(3840, 2160, 1, balanced);
    expect(wide.width * wide.height).toBeLessThanOrEqual(balanced.maxPixels * 1.01);
    expect(pictureSize(10_000, 20, 1, { ...balanced, maxPixels: 1e9 }, 1, 4096).width).toBe(4096);
    expect(pictureSize(0, 0, 1, balanced)).toMatchObject({ width: 1, height: 1 });
  });

  const run = (scaler: QualityScaler, seconds: number, fps: (step: number) => number, maxFps = 60) => {
    for (let t = 0; t < seconds; ) {
      const interval = 1 / fps(scaler.step);
      scaler.push(interval, maxFps);
      t += interval;
    }
  };

  it("goes down while frames are late, and carefully up again", () => {
    const scaler = new QualityScaler();
    run(scaler, 5, () => 60);
    expect(scaler.step).toBe(0);
    // Fast enough from the second step on.
    run(scaler, 12, (step) => [30, 40, 60, 60, 60, 60][step]);
    expect(scaler.step).toBeGreaterThanOrEqual(1);
    expect(scaler.reduced).toBe(true);
    let changes = 0;
    let before = scaler.step;
    for (let i = 0; i < 60 * 300; i += 1) {
      scaler.push([1 / 30, 1 / 40, 1 / 60][Math.min(2, scaler.step)], 60);
      if (scaler.step !== before) changes += 1;
      before = scaler.step;
    }
    // Every try that fails makes the next one wait longer.
    expect(changes).toBeLessThan(16);
  });

  it("gives up when something else sets the pace", () => {
    const scaler = new QualityScaler();
    run(scaler, 40, () => 30);
    expect(scaler.step).toBe(0);
  });

  it("isn't irritated by a page that stood still, or by late frames without work", () => {
    const scaler = new QualityScaler();
    for (let i = 0; i < 50; i += 1) scaler.push(20, 60);
    for (let i = 0; i < 500; i += 1) scaler.push(1 / 30, 60, 0.002);
    expect(scaler.step).toBe(0);
  });

  it("never changes what the person chose, only a copy", () => {
    const scaler = new QualityScaler();
    scaler.step = 5;
    const cut = scaler.apply(PROFILES.high);
    expect(cut.effects).toBeLessThan(PROFILES.high.effects);
    expect(cut.shaderSteps).toBeGreaterThanOrEqual(0.25);
    expect(PROFILES.high.effects).toBe(3);
  });
});

describe("capabilities", () => {
  it("orders the backends", () => {
    expect(backendOrder({ webgl2: true, canvas2d: true })).toEqual(["webgl2", "canvas2d", "lite"]);
    expect(backendOrder({ webgl2: true, canvas2d: true }, "canvas2d")).toEqual(["canvas2d", "lite"]);
    expect(backendOrder({ webgl2: false, canvas2d: true }, "webgl2")).toEqual(["canvas2d", "lite"]);
    expect(backendOrder({ webgl2: false, canvas2d: false })).toEqual(["lite"]);
  });
  it("starts small where WebGL is drawn by the processor", () => {
    expect(isSoftware("ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device), SwiftShader driver)")).toBe(true);
    expect(isSoftware("ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11)")).toBe(false);
    expect(suggestedProfile({ ...CAPABLE, software: true })).toBe("low");
    expect(suggestedProfile(CAPABLE)).toBe("balanced");
  });
});

describe("captureSize", () => {
  it("keeps the shape within what is possible", () => {
    expect(captureSize({ width: 3840, height: 2160 }, 16_384)).toEqual({ width: 3840, height: 2160 });
    expect(captureSize({ width: 16_384, height: 8192 }, 16_384)).toEqual({ width: 8192, height: 4096 });
    expect(captureSize({ width: 8192, height: 4096 }, 4096)).toEqual({ width: 4096, height: 2048 });
    expect(captureSize({ width: Number.NaN, height: -4 }, 0)).toEqual({ width: 1920, height: 1 });
  });
});

describe("cleanSafety", () => {
  it("takes the safe choice for whatever isn't clear", () => {
    expect(cleanSafety(null)).toEqual(DEFAULT_SAFETY);
    expect(cleanSafety({ flashing: "FULL", motion: 3, brightness: 0, contrast: "2", intensity: 9, speed: Number.NaN })).toEqual({ ...DEFAULT_SAFETY, brightness: 0.1 });
    expect(cleanSafety({ flashing: "full", motion: "reduced" })).toMatchObject({ flashing: "full", motion: "reduced" });
  });
});

describe("the ticker", () => {
  function clock() {
    let hidden = false;
    let turn = () => {};
    const frames: ((now: number) => void)[] = [];
    const timers: (() => void)[] = [];
    let now = 0;
    const env: TickerEnv = {
      request: (callback) => frames.push(callback),
      cancel: () => void (frames.length = 0),
      later: (callback) => timers.push(callback),
      clear: () => void (timers.length = 0),
      now: () => now,
      hidden: () => hidden,
      onVisibility: (listener) => ((turn = listener), () => (turn = () => {})),
    };
    return {
      ticker: new Ticker(env),
      frames,
      timers,
      screen(count: number, hz = 60) {
        for (let i = 0; i < count; i += 1) {
          now += 1000 / hz;
          for (const callback of frames.splice(0)) callback(now);
        }
      },
      hide: (value: boolean) => ((hidden = value), turn()),
    };
  }

  it("gives each its own rate, also when the screen is faster", () => {
    const c = clock();
    const count = { fast: 0, slow: 0, odd: 0 };
    c.ticker.add({ maxFps: 60, tick: () => ((count.fast += 1), true) });
    c.ticker.add({ maxFps: 30, tick: () => ((count.slow += 1), true) });
    c.ticker.add({ maxFps: 24, tick: () => ((count.odd += 1), true) });
    c.screen(144 * 4, 144);
    expect(count.fast / 4).toBeCloseTo(60, -0.6);
    expect(count.slow / 4).toBeCloseTo(30, -0.6);
    expect(count.odd / 4).toBeCloseTo(24, -0.6);
  });

  it("asks for no frame when nobody has anything to do", () => {
    const c = clock();
    let busy = true;
    const entry = c.ticker.add({ maxFps: 60, tick: () => busy });
    c.screen(3);
    expect(c.frames).toHaveLength(1);
    busy = false;
    c.screen(1);
    expect(c.frames).toHaveLength(0);
    expect(entry.wake()).toBe(true);
    expect(entry.wake()).toBe(false);
    expect(c.frames).toHaveLength(1);
    entry.remove();
    expect(c.frames).toHaveLength(0);
  });

  it("stops with a hidden page, and keeps a slow timer for those that feed something", () => {
    const c = clock();
    const seen: boolean[] = [];
    c.ticker.add({ maxFps: 60, tick: () => true });
    c.hide(true);
    expect([c.frames.length, c.timers.length]).toEqual([0, 0]);
    c.ticker.add({ maxFps: 60, keepAlive: true, tick: (_now, hidden) => (seen.push(hidden), true) });
    expect([c.frames.length, c.timers.length]).toEqual([0, 1]);
    c.timers.splice(0)[0]();
    expect(seen).toEqual([true]);
    // A shell whose page never counts as hidden says it itself.
    c.hide(false);
    c.ticker.setVisible(false);
    expect(c.frames).toHaveLength(0);
    c.ticker.setVisible(null);
    expect(c.frames).toHaveLength(1);
  });

  it("goes on with the others when one fails", () => {
    const c = clock();
    let good = 0;
    c.ticker.add({
      maxFps: 60,
      tick: () => {
        throw new Error("no");
      },
    });
    c.ticker.add({ maxFps: 60, tick: () => ((good += 1), true) });
    c.screen(5);
    expect(good).toBe(5);
  });
});

describe("the watchdog", () => {
  it("strikes after three long frames in ten seconds, but not while a preset starts", () => {
    const store = new MemoryStore();
    const dog = new Watchdog(store, () => 0, "a");
    dog.start("x");
    expect([dog.frame(0.9), dog.frame(0.5), dog.frame(0.5), dog.frame(0.02)]).toEqual([false, false, false, false]);
    expect(dog.frame(0.5)).toBe(true);
    expect(dog.strikes("x")).toBe(1);
    // It has been stopped: nothing counts until the next start.
    expect(dog.frame(0.5)).toBe(false);
  });

  it("takes a tab that died while starting as a strike, and three make a preset problematic", () => {
    const store = new MemoryStore();
    let now = 0;
    for (let i = 1; i <= 3; i += 1) {
      new Watchdog(store, () => now, "tab").start("preset:heavy");
      // The tab dies here. The next one has the same window.
      now += 1000;
      expect(new Watchdog(store, () => now, "tab").strikes("preset:heavy")).toBe(i);
    }
    const dog = new Watchdog(store, () => now, "tab");
    expect(dog.problematic("preset:heavy")).toBe(true);
    expect(dog.list()).toEqual(["preset:heavy"]);
    dog.forgive("preset:heavy");
    expect(dog.problematic("preset:heavy")).toBe(false);
    expect(dog.list()).toEqual([]);
  });

  it("leaves markers of other windows alone while they may be alive", () => {
    const store = new MemoryStore();
    new Watchdog(store, () => 0, "one").start("x");
    expect(new Watchdog(store, () => 5000, "two").strikes("x")).toBe(0);
    expect(new Watchdog(store, () => 60_000, "two").strikes("x")).toBe(1);
  });

  it("takes the marker away after a healthy while, and when it stops in good order", () => {
    const store = new MemoryStore();
    const dog = new Watchdog(store, () => 0, "a");
    dog.start("x");
    for (let i = 0; i < 400; i += 1) dog.frame(1 / 60);
    expect(store.keys()).toEqual([]);
    dog.start("y");
    dog.stop();
    expect(store.keys()).toEqual([]);
  });

  it("copes with rubbish in the store", () => {
    const store = new MemoryStore();
    store.set("sonara.visualizer.strikes", "[1,");
    store.set("sonara.visualizer.starting.z", "nonsense");
    const dog = new Watchdog(store, () => 0, "a");
    expect(dog.strikes("__proto__")).toBe(0);
    store.set("sonara.visualizer.strikes", '{"a":null,"b":{"n":"9"},"c":{"n":3,"at":1}}');
    expect(dog.list()).toEqual(["c"]);
    dog.start("x");
    expect(store.get("sonara.visualizer.starting.z")).toBeNull();
  });
});

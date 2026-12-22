import { describe, expect, it } from "vitest";
import { Viewpoint } from "./parallax";

const still = { x: 0, y: 0, pressed: false, active: false };

function run(view: Viewpoint, seconds: number, pointer = still, motion = 1, from = 0): Viewpoint {
  for (let i = 0; i < seconds * 60; i += 1) view.update({ pointer, time: from + i / 60, wall: 1 / 60, motion });
  return view;
}

describe("the viewpoint of parallax", () => {
  it("follows the pointer smoothly while it rests on the picture", () => {
    const view = new Viewpoint();
    const pointer = { x: 0.8, y: -0.5, pressed: false, active: true };
    view.update({ pointer, time: 0, wall: 1 / 60, motion: 1 });
    // No jump in one frame.
    expect(view.x).toBeLessThan(0.05);
    run(view, 4, pointer);
    expect(view.x).toBeCloseTo(0.8, 2);
    expect(view.y).toBeCloseTo(-0.5, 2);
  });

  it("wanders slowly without a pointer, and all but stands with reduced motion", () => {
    const seen = (motion: number) => {
      const view = new Viewpoint();
      let most = 0;
      for (let s = 0; s < 60; s += 1) most = Math.max(most, Math.abs(run(view, 1, still, motion, s).x));
      return most;
    };
    expect(seen(1)).toBeGreaterThan(0.3);
    expect(seen(1)).toBeLessThanOrEqual(0.7);
    expect(seen(0.15)).toBeLessThan(0.02);
  });

  it("is the same for every layer that asks at the same moment", () => {
    const a = run(new Viewpoint(), 3);
    const b = run(new Viewpoint(), 3);
    expect([a.x, a.y]).toEqual([b.x, b.y]);
  });
});

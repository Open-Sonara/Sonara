import { describe, expect, it } from "vitest";
import { widthsOnTwo } from "./dashboard";
import { dropAt, type DropSection, pulledSize, scrollBy } from "./dropping";

const box = (id: string, left: number, top: number, w = 100, h = 100) => ({ id, left, top, right: left + w, bottom: top + h });
/** Two rows of two, and an empty section below. */
const PAGE: DropSection[] = [
  { left: 0, top: 0, right: 220, bottom: 220, widgets: [box("a", 0, 0), box("b", 120, 0), box("c", 0, 120), box("d", 120, 120)] },
  { left: 0, top: 260, right: 220, bottom: 300, widgets: [] },
];

describe("where a dragged widget lands", () => {
  it("goes beside the widget under the pointer, counted without itself", () => {
    expect(dropAt(PAGE, "a", 210, 50, true)).toEqual({ place: { section: 0, index: 1 }, mark: { id: "b", side: "after" } });
    expect(dropAt(PAGE, "d", 10, 50, true)).toEqual({ place: { section: 0, index: 0 }, mark: { id: "a", side: "before" } });
  });
  it("goes above or below where widgets stand under each other", () => {
    expect(dropAt(PAGE, "d", 90, 10, false)).toMatchObject({ mark: { id: "a", side: "before" } });
    expect(dropAt(PAGE, "d", 10, 90, false)).toMatchObject({ mark: { id: "a", side: "after" } });
  });
  it("finds the nearest section, also an empty one", () => {
    expect(dropAt(PAGE, "a", 50, 900, true)).toEqual({ place: { section: 1, index: 0 }, mark: null });
    expect(dropAt([], "a", 1, 1, true)).toBeNull();
  });
});

describe("pulling a corner", () => {
  const step = { column: 200, row: 240 };
  it("follows in whole columns and rows, within what there is", () => {
    expect(pulledSize({ w: 2, h: 1 }, 210, 10, step, 4)).toEqual({ w: 3, h: 1 });
    expect(pulledSize({ w: 2, h: 1 }, -900, 900, step, 4)).toEqual({ w: 1, h: 3 });
    expect(pulledSize({ w: 1, h: 1 }, 900, 0, step, 2)).toEqual({ w: 2, h: 1 });
  });
});

it("scrolls near the edges, faster the nearer", () => {
  expect(scrollBy(400, 0, 800)).toBe(0);
  expect(scrollBy(60, 0, 800)).toBeLessThan(0);
  expect(scrollBy(5, 0, 800)).toBeLessThan(scrollBy(60, 0, 800));
  expect(scrollBy(900, 0, 800)).toBe(16);
});

describe("on two columns", () => {
  const of = (...sizes: [number, number][]) => widthsOnTwo(sizes.map(([w, h]) => ({ size: { w, h } })));
  it("a narrow widget that would stand alone takes both", () => {
    expect(of([1, 1], [1, 1], [1, 1], [4, 1])).toEqual([1, 1, 2, 2]);
    expect(of([1, 1], [2, 1], [1, 1], [1, 1])).toEqual([2, 2, 1, 1]);
  });
  it("leaves widgets beside a high one to the browser", () => expect(of([1, 2], [1, 1], [1, 1])).toEqual([1, 1, 1]));
});

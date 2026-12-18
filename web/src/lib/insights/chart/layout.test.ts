import { describe, expect, it } from "vitest";
import { CROSSING_SLOTS, OTHER_COLOR, seriesColors, SINGLE_COLOR } from "./color";
import { wave } from "./fixtures";
import { type Box, markAt, type MarkPlace, moveMark, placeTooltip } from "./interact";
import { everyNth, fitText, spreadLabels, textWidth, wrapText } from "./measure";
import { arcPath, donutSlices, pointAt, radarPath, radarPoints, sliceBox } from "./polar";
import { sumBefore } from "./prepare";
import { bandPath, flowOf, sankeyLayout } from "./sankey";
import { binPoints2d, groupPoints, thinLine, topPoints } from "./thin";
import { treemapLayout } from "./treemap";
import type { ChartPoint } from "./types";

const p = (key: string, value: number | null, more: Partial<ChartPoint> = {}): ChartPoint => ({ key, label: key, value, ...more });

describe("text without a browser", () => {
  it("counts wide and full-width letters as wide", () => {
    expect(textWidth("iii")).toBeLessThan(textWidth("nnn"));
    expect(textWidth("坂本", 10)).toBeGreaterThan(textWidth("ab", 10));
    expect(textWidth("a", 22)).toBeCloseTo(textWidth("a", 11) * 2);
  });

  it("shortens with an ellipsis that fits, or leaves it out", () => {
    const name = "Godspeed You! Black Emperor";
    const short = fitText(name, 80, 12);
    expect(short).toMatch(/…$/);
    expect(textWidth(short, 12)).toBeLessThanOrEqual(80);
    expect(fitText(name, 1000)).toBe(name);
    expect(fitText(name, 10)).toBe("");
  });

  it("breaks between words and shortens the last line", () => {
    const lines = wrapText("Godspeed You! Black Emperor", 80, 12, 2);
    expect(lines).toHaveLength(2);
    expect(lines.every((l) => textWidth(l, 12) <= 80)).toBe(true);
    expect(wrapText("Björk", 200)).toEqual(["Björk"]);
    expect(wrapText("Incomprehensibilities", 12)).toEqual([]);
  });
});

describe("labels that would touch", () => {
  it("are shown every nth, evenly spread", () => {
    const spans = Array.from({ length: 12 }, (_, i) => ({ at: i * 20, width: 30 }));
    const shown = everyNth(spans);
    expect(shown.flatMap((s, i) => (s ? [i] : []))).toEqual([0, 2, 4, 6, 8, 10]);
    expect(everyNth(spans, 8, 10)[0]).toBe(false);
  });

  it("are moved apart as little as needed, inside their limits", () => {
    const moved = spreadLabels([50, 52, 54, 120], 14, 0, 130)!;
    const sorted = [...moved].sort((a, b) => a - b);
    expect(sorted.slice(1).every((v, i) => v - sorted[i] >= 14 - 1e-9)).toBe(true);
    expect(moved[3]).toBe(120);
    expect(moved[1]).toBeCloseTo(52);
    expect(spreadLabels([128, 129], 14, 0, 130)!.every((v) => v <= 130)).toBe(true);
    expect(spreadLabels([1, 2, 3], 14, 0, 20)).toBeNull();
    expect(spreadLabels([], 14, 0, 20)).toEqual([]);
  });
});

const inside = (r: { x: number; y: number; w: number; h: number }, w: number, h: number) => r.x >= -1e-6 && r.y >= -1e-6 && r.x + r.w <= w + 1e-6 && r.y + r.h <= h + 1e-6;

describe("treemapLayout", () => {
  it("gives every value its area, without overlaps, inside the box", () => {
    const values = [60, 30, 25, 14, 9, 5, 3, 2, 1, 1];
    const rects = treemapLayout(values, 400, 250);
    const total = values.reduce((a, b) => a + b, 0);
    expect(rects).toHaveLength(values.length);
    for (const r of rects) {
      expect(inside(r, 400, 250)).toBe(true);
      expect((r.w * r.h) / (400 * 250)).toBeCloseTo(values[r.index] / total, 6);
    }
    for (const a of rects) for (const b of rects) if (a !== b) expect(Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x) > 1e-6 && Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y) > 1e-6).toBe(false);
  });

  it("keeps them close to square", () => {
    const rects = treemapLayout(Array.from({ length: 30 }, (_, i) => 10 + wave(i) * 90), 600, 300);
    const ratios = rects.map((r) => Math.max(r.w / r.h, r.h / r.w)).sort((a, b) => a - b);
    expect(ratios[Math.floor(ratios.length / 2)]).toBeLessThan(2);
  });

  it("leaves out nothing, less than nothing and what isn't known", () => {
    expect(treemapLayout([0, -4, null, Number.NaN, 3], 100, 100)).toEqual([{ index: 4, x: 0, y: 0, w: 100, h: 100 }]);
    expect(treemapLayout([], 100, 100)).toEqual([]);
    expect(treemapLayout([1], 0, 100)).toEqual([]);
  });
});

describe("sankeyLayout", () => {
  const point = (key: string, value: number | null): ChartPoint => ({ key, label: key, value });
  const flow = flowOf([
    { key: "cd", label: "CD", points: [point("lossless", 40), point("lossy", 5)] },
    { key: "shop", label: "Shop", points: [point("lossless", 10), point("lossy", 30)] },
    { key: "none", label: "None", points: [point("lossless", null), point("lossy", 0)] },
  ]);
  const { nodes, links } = sankeyLayout(flow, 600, 300);

  it("keeps what flows in and out, and leaves out what doesn't flow", () => {
    expect(nodes.map((n) => n.key).sort()).toEqual(["0:cd", "0:shop", "1:lossless", "1:lossy"]);
    for (const n of nodes) {
      const mine = links.filter((l) => l.from.key === n.key || l.to.key === n.key);
      expect(mine.reduce((s, l) => s + l.thickness, 0)).toBeCloseTo(n.h, 6);
      expect(inside({ x: n.x, y: n.y, w: 10, h: n.h }, 600, 300)).toBe(true);
    }
  });

  it("puts bands side by side, never on top of each other, at both ends", () => {
    for (const n of nodes) {
      for (const [end, mid] of [["from", "y0"], ["to", "y1"]] as const) {
        const spans = links.filter((l) => l[end].key === n.key).map((l) => [l[mid] - l.thickness / 2, l[mid] + l.thickness / 2]).sort((a, b) => a[0] - b[0]);
        spans.forEach((s, i) => i > 0 && expect(s[0]).toBeGreaterThanOrEqual(spans[i - 1][1] - 1e-6));
      }
    }
    expect(bandPath(links[0])).toMatch(/^M[\d.,-]+C/);
  });

  it("has nothing to lay out for nothing", () => {
    expect(sankeyLayout({ nodes: [{ key: "a", label: "a", layer: 0 }], links: [] }, 100, 100)).toEqual({ nodes: [], links: [] });
  });

  it("places three steps in three columns", () => {
    const three = sankeyLayout({ nodes: ["a", "b", "c"].map((key, layer) => ({ key, label: key, layer })), links: [{ from: "a", to: "b", value: 5 }, { from: "b", to: "c", value: 3 }] }, 300, 100);
    expect(three.nodes.map((n) => n.x)).toEqual([0, 145, 290]);
    expect(three.nodes[1].value).toBe(5);
  });
});

describe("circles", () => {
  it("start at the top and go clockwise", () => {
    expect(pointAt(0, 0, 10, 0)).toEqual({ x: expect.closeTo(0), y: expect.closeTo(-10) });
    expect(pointAt(0, 0, 10, 0.25)).toEqual({ x: expect.closeTo(10), y: expect.closeTo(0) });
  });

  it("slice a whole, and leave the rest open when the whole is larger", () => {
    const slices = donutSlices([2, 0, 1, null, -3, 1]);
    expect(slices.map((s) => [s.index, s.share])).toEqual([[0, 0.5], [2, 0.25], [5, 0.25]]);
    expect(slices.at(-1)!.end).toBeCloseTo(1);
    expect(donutSlices([1, 1], 4).at(-1)!.end).toBeCloseTo(0.5);
    expect(donutSlices([0, null])).toEqual([]);
  });

  it("draw a full ring and a sliver without breaking", () => {
    expect(arcPath(50, 50, 20, 40, 0, 1)).not.toContain("NaN");
    expect(arcPath(50, 50, 20, 40, 0.2, 0.201)).not.toContain("NaN");
  });

  it("know the box of a slice, also where the arc bulges past its ends", () => {
    const box = sliceBox(0, 0, 5, 10, 0.125, 0.375);
    expect(box.x + box.w).toBeCloseTo(10);
    expect(box.x).toBeCloseTo(5 * Math.SQRT1_2);
    expect(sliceBox(0, 0, 5, 10, 0, 1)).toEqual({ x: expect.closeTo(-10), y: expect.closeTo(-10), w: expect.closeTo(20), h: expect.closeTo(20) });
  });

  it("leave a radar open where a spoke isn't known", () => {
    const points = radarPoints([1, null, 0.5, 2], 0, 0, 10, (v) => v);
    expect(points[1]).toBeNull();
    expect(Math.hypot(points[3]!.x, points[3]!.y)).toBeCloseTo(10);
    expect(radarPath(points)).toMatchObject({ closed: false });
    expect(radarPath(points.filter(Boolean))).toMatchObject({ closed: true, d: expect.stringMatching(/Z$/) });
  });
});

describe("less to draw", () => {
  const many = Array.from({ length: 5000 }, (_, x) => ({ x, y: x === 3210 ? 1000 : wave(x) * 10 }));

  it("keeps the ends and the peak of a long line", () => {
    const kept = thinLine(many, 300);
    expect(kept).toHaveLength(300);
    expect(kept[0]).toBe(0);
    expect(kept.at(-1)).toBe(4999);
    expect(kept).toContain(3210);
    expect([...kept].sort((a, b) => a - b)).toEqual(kept);
    expect(thinLine(many.slice(0, 5), 300)).toEqual([0, 1, 2, 3, 4]);
  });

  it("gathers every scattered point into exactly one bin", () => {
    const bins = binPoints2d(many, 20);
    expect(bins.reduce((n, b) => n + b.members.length, 0)).toBe(5000);
  });

  it("groups neighbors: sums or highs, unknown only when all of it is", () => {
    const points = [p("a", 1), p("b", 4, { estimated: true }), p("c", null), p("d", null), p("e", null), p("f", 2)];
    const added = groupPoints(points, 2, true);
    expect(added.map((g) => g.value)).toEqual([5, null, 2]);
    expect(added[0]).toMatchObject({ estimated: true, grouped: 2 });
    expect(added[2].note).toBe("1 of 2 not recorded");
    expect(groupPoints(points, 3, false).map((g) => g.value)).toEqual([4, 2]);
  });

  it("folds the smallest into Other only where they add up", () => {
    const points = [p("a", 5), p("b", 1), p("c", 9), p("d", 2), p("e", null)];
    expect(topPoints(points, 2, true).points).toEqual([points[0], points[2], expect.objectContaining({ key: "other", value: 3, longLabel: "Other (3)" })]);
    expect(topPoints(points, 2, false)).toEqual({ points: [points[0], points[2]], left: 3 });
    expect(topPoints(points, 9, true).left).toBe(0);
    // The engine's own "Other" stays one, instead of becoming part of a second one.
    const own = [p("a", 5), p("b", 4), p("other", 90)];
    expect(topPoints(own, 2, true).points.filter((q) => q.key === "other")).toEqual([own[2]]);
  });
});

describe("the earlier period of several points", () => {
  const whole = [p("a", 4, { previous: 2 }), p("b", 3, { previous: 0 }), p("c", null)];
  const part = [p("a", 4, { previous: 2 }), p("b", 3, { previous: null })];

  it("is a sum only when it's known for the same points", () => {
    expect(sumBefore(whole)).toBe(2);
    expect(sumBefore(part)).toBeNull();
    expect(sumBefore([p("a", 4, { previous: 2 }), p("b", null, { previous: 9 })])).toBeNull();
    expect(sumBefore([])).toBeNull();
  });

  it("goes into Other and into longer steps like that", () => {
    expect(groupPoints(whole, 3, true)[0].previous).toBe(2);
    expect(groupPoints(part, 2, true)[0].previous).toBeNull();
    expect(groupPoints(part, 2, false)[0].previous).toBe(2);
    const last = (points: ChartPoint[]) => topPoints([p("top", 50, { previous: 40 }), ...points], 1, true).points[1];
    expect(last(whole).previous).toBe(2);
    expect(last(part).previous).toBeNull();
    expect(last([p("a", 1), p("b", 2)])).not.toHaveProperty("previous");
  });
});

describe("moving between marks", () => {
  const mark = (row: number, col: number): MarkPlace => ({ row, col, box: { x: col * 10, y: row * 10, w: 8, h: 8 } });
  const grid = [0, 1, 2].flatMap((row) => Array.from({ length: 20 }, (_, col) => mark(row, col)));

  it("goes along a row, between rows, and stops at the ends", () => {
    expect(moveMark(grid, 0, "ArrowRight")).toBe(1);
    expect(moveMark(grid, 0, "ArrowLeft")).toBe(0);
    expect(moveMark(grid, 5, "ArrowDown")).toBe(25);
    expect(moveMark(grid, 5, "ArrowUp")).toBe(5);
    expect(moveMark(grid, 25, "Home")).toBe(20);
    expect(moveMark(grid, 25, "End")).toBe(39);
    expect(moveMark(grid, 25, "End", true)).toBe(59);
    expect(moveMark(grid, 25, "Home", true)).toBe(0);
    expect(moveMark(grid, 20, "PageDown")).toBe(22);
  });

  it("uses all four arrows where there's only one row or column", () => {
    const row = Array.from({ length: 4 }, (_, col) => mark(0, col));
    expect(moveMark(row, 1, "ArrowDown")).toBe(2);
    const column = Array.from({ length: 4 }, (_, r) => mark(r, 0));
    expect(moveMark(column, 1, "ArrowRight")).toBe(2);
    expect(moveMark(column, 1, "ArrowUp")).toBe(0);
  });

  it("finds the nearest column where rows differ, and leaves other keys alone", () => {
    const uneven = [mark(0, 0), mark(0, 5), mark(1, 4)];
    expect(moveMark(uneven, 2, "ArrowUp")).toBe(1);
    expect(moveMark(uneven, 0, "a")).toBeNull();
    expect(moveMark([], 0, "ArrowRight")).toBeNull();
  });
});

describe("a pointer", () => {
  const marks = [{ box: { x: 0, y: 0, w: 4, h: 4 } }, { box: { x: 40, y: 90, w: 4, h: 4 } }];

  it("means the mark it's on or close to", () => {
    expect(markAt(marks, 10, 2)).toBe(0);
    expect(markAt(marks, 60, 20)).toBeNull();
  });

  it("means a date on a line, however far above it", () => {
    expect(markAt(marks, 38, 2, { along: "x" })).toBe(1);
  });
});

describe("placeTooltip", () => {
  const bounds = { w: 300, h: 200 };
  const size = { w: 120, h: 70 };
  const covers = (mark: Box, at: { left: number; top: number }) => Math.min(at.left + size.w, mark.x + mark.w) > Math.max(at.left, mark.x) && Math.min(at.top + size.h, mark.y + mark.h) > Math.max(at.top, mark.y);

  it("never covers its own mark, wherever that is", () => {
    for (const aside of [false, true])
      for (let x = 0; x <= 290; x += 29)
        for (let y = 0; y <= 190; y += 19)
          for (const h of [4, 60, 200]) {
            const mark = { x, y: Math.min(y, 200 - Math.min(h, 200)), w: 10, h };
            const at = placeTooltip(mark, size, bounds, { aside });
            expect(covers(mark, at)).toBe(false);
            expect(at.left).toBeGreaterThanOrEqual(0);
            expect(at.left + size.w).toBeLessThanOrEqual(bounds.w);
          }
  });

  it("goes beside a column rather than over its foot", () => {
    const mark = { x: 100, y: 10, w: 20, h: 60 };
    expect(placeTooltip(mark, size, bounds).side).toBe("below");
    expect(placeTooltip(mark, size, bounds, { aside: true }).side).toBe("right");
  });
});

describe("colors", () => {
  it("give one series the accent and several their own slot each", () => {
    expect(seriesColors([{ key: "a" }])).toEqual([SINGLE_COLOR]);
    const seven = seriesColors(Array.from({ length: 7 }, (_, i) => ({ key: String(i) })));
    expect(new Set(seven).size).toBe(7);
    expect(seriesColors(Array.from({ length: 8 }, (_, i) => ({ key: String(i) })))[7]).toBe(OTHER_COLOR);
  });

  it("stay with a series when others are filtered away, and Other is gray", () => {
    const all = seriesColors([{ key: "a" }, { key: "b" }, { key: "c" }, { key: "other" }]);
    expect(seriesColors([{ key: "c", slot: 3 }, { key: "other" }])).toEqual([all[2], OTHER_COLOR]);
    expect(seriesColors([{ key: "a", slot: 1 }, { key: "x" }])[1]).not.toBe(all[0]);
    expect(CROSSING_SLOTS).toHaveLength(3);
  });
});

import { describe, expect, it } from "vitest";
import { contrast, parseHex } from "../../scene/color";
import { armAngle, Drops, edgeAt, extent, layoutOf, PIVOT, ARM, sleeveWay } from "../artwork/shape";
import { gradePixels, goalOf } from "../backdrop/layer";
import { nightLight, timeParts } from "../clock/layer";
import { itemAt, lineFrom, modelOf, pagesOf, posterRows, sungOf } from "../lyrics/model";
import { filledIn } from "../text/layer";
import { clockOf, presence } from "../track-info/layer";
import { cropFor, wholeIn } from "../video/frame";
import { averaged, exposure } from "./cover";
import { dice } from "./fallback-cover";
import { apart, readable } from "./ink";
import { lean, newRegion, regionOf, unitOf } from "./place";
import { CAMERA, planeMatrix } from "./plane";
import { breakable, piecesOf, runsFromRight, setText } from "./type";

/** Every character 10 wide, letters of Chinese and Japanese 20. */
const measure = (text: string) => [...text].reduce((sum, c) => sum + (/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u.test(c) ? 20 : 10), 0);
const rowsOf = (setting: ReturnType<typeof setText>, text: string) => setting.rows.map((row) => setting.tokens.slice(row.first, row.last + 1).sort((a, b) => a.from - b.from).map((t) => text.slice(t.from, t.to)).join("").trim());
const NO_INSETS = { top: 0, right: 0, bottom: 0, left: 0 };

describe("setting text", () => {
  it("breaks into even rows and never leaves a word alone", () => {
    const text = "Hold on to the evening, hold on to the sound";
    const setting = setText(text, 300, 3, measure);
    expect(setting.cut).toBe(false);
    expect(setting.rows).toHaveLength(2);
    const [a, b] = rowsOf(setting, text);
    expect(`${a} ${b}`).toBe(text);
    expect(Math.abs(a.length - b.length)).toBeLessThan(8);
    expect(setting.width).toBeLessThanOrEqual(300);
  });

  it("shortens with an ellipsis what doesn't fit, and still fits", () => {
    const setting = setText("one two three four five six seven eight nine ten", 100, 2, measure);
    expect(setting.cut).toBe(true);
    expect(setting.rows).toHaveLength(2);
    expect(setting.tokens.at(-1)!.text.endsWith("…")).toBe(true);
    for (const row of setting.rows) expect(row.width).toBeLessThanOrEqual(100);
  });

  it("knows which way a text runs, and places words from the right", () => {
    expect(runsFromRight("שלום עולם")).toBe(true);
    expect(runsFromRight("مرحبا")).toBe(true);
    expect(runsFromRight("hello")).toBe(false);
    expect(runsFromRight("123 …")).toBeNull();
    const text = "שלום עולם יפה";
    const setting = setText(text, 1000, 1, measure);
    expect(setting.rtl).toBe(true);
    const [first, second] = setting.tokens;
    // The first word read stands right of the second.
    expect(first.x).toBeGreaterThan(second.x);
    expect(first.rtl).toBe(true);
  });

  it("keeps a run of the other direction in its own order", () => {
    const text = "שלום hello world שלום";
    const setting = setText(text, 1000, 1, measure);
    const hello = setting.tokens.find((t) => t.text.startsWith("hello"))!;
    const world = setting.tokens.find((t) => t.text.startsWith("world"))!;
    expect(hello.rtl).toBe(false);
    expect(world.x).toBeGreaterThan(hello.x);
  });

  it("breaks Chinese and Japanese between characters, not before closing marks", () => {
    const text = "東京の夜はとても静かです。私は歌う。";
    const setting = setText(text, 200, 4, measure);
    expect(setting.rows.length).toBeGreaterThan(1);
    for (const row of rowsOf(setting, text)) expect(row).not.toMatch(/^[。、]/);
    expect(rowsOf(setting, text).join("")).toBe(text);
  });

  it("breaks at spaces and after hyphens between words", () => {
    expect(breakable("well-known songs")).toEqual(["well-", "known ", "songs"]);
    expect(breakable("a b").join("")).toBe("a b");
  });

  it("finds where stretches of the text stand, also over several rows", () => {
    const text = "every window keeps a little of the sun";
    const setting = setText(text, 200, 3, measure);
    const pieces = piecesOf(setting, [{ from: 0, to: 6 }, { from: 6, to: 13 }, { from: 0, to: text.length }], measure);
    expect(pieces[0]).toHaveLength(1);
    expect(pieces[0][0]).toMatchObject({ row: 0, x: 0, width: 50 });
    expect(pieces[1][0].x).toBe(60);
    // A stretch over all the words has a piece in every row.
    expect(new Set(pieces[2].map((p) => p.row)).size).toBe(setting.rows.length);
  });
});

describe("places", () => {
  it("lean on their edge and keep out of what the page covers", () => {
    const size = { width: 1000, height: 500 };
    const region = regionOf("bottom_right", size, { top: 0, right: 0.1, bottom: 0.2, left: 0 }, 10, newRegion());
    expect(region).toEqual({ x: 10, y: 10, width: 1000 - 10 - 100 - 10, height: 500 - 10 - 100 - 10, alignX: 1, alignY: 1 });
    expect(lean(region.x, region.width, 100, region.alignX) + 100).toBe(region.x + region.width);
    expect(lean(0, 100, 20, 0)).toBe(40);
    expect(unitOf({ width: 1280, height: 720 })).toBeCloseTo(720, -1);
  });

  it("put the halves side by side when wide and one above the other when tall", () => {
    const wide = regionOf("end", { width: 1600, height: 900 }, NO_INSETS, 0, newRegion());
    expect(wide.x).toBeGreaterThan(700);
    expect(wide.height).toBe(900);
    const tall = regionOf("end", { width: 400, height: 900 }, NO_INSETS, 0, newRegion());
    expect(tall.x).toBe(0);
    expect(tall.y).toBeGreaterThan(450);
    const start = regionOf("start", { width: 400, height: 900 }, NO_INSETS, 0, newRegion());
    expect(start.y + start.height).toBeLessThanOrEqual(tall.y);
  });
});

describe("a plane in space", () => {
  const apply = (m: Float32Array, x: number, y: number) => {
    const w = m[3] * x + m[7] * y + m[15];
    return [(m[0] * x + m[4] * y + m[12]) / w, (m[1] * x + m[5] * y + m[13]) / w];
  };
  it("draws what lies at z = 0 as large as it is, and what is nearer larger", () => {
    const m = planeMatrix(new Float32Array(16), { x: 0, y: 0, z: 0, yaw: 0, pitch: 0, roll: 0, scale: 1 }, 2);
    expect(apply(m, 1, 1)).toEqual([0.5, 1]);
    const near = planeMatrix(new Float32Array(16), { x: 0, y: 0, z: CAMERA / 2, yaw: 0, pitch: 0, roll: 0, scale: 1 }, 1);
    expect(apply(near, 1, 0)[0]).toBeCloseTo(2);
  });
  it("tips backwards: the far edge looks smaller", () => {
    const m = planeMatrix(new Float32Array(16), { x: 0, y: 0, z: 0, yaw: 0, pitch: -40, roll: 0, scale: 1 }, 1);
    const top = apply(m, 1, 1);
    const bottom = apply(m, 1, -1);
    expect(Math.abs(top[0])).toBeLessThan(Math.abs(bottom[0]));
    for (const v of m) expect(Number.isFinite(v)).toBe(true);
  });
});

describe("colors of text", () => {
  const ground = parseHex("#101018", new Float32Array(4));
  it("are moved until they can be read, keeping their hue", () => {
    const dull = parseHex("#303040", new Float32Array(4));
    const out = readable(dull, ground, 4.5, new Float32Array(4));
    expect(contrast(out, ground)).toBeGreaterThanOrEqual(4.5);
    expect(out[2]).toBeGreaterThan(out[0]);
    const light = parseHex("#f0f0f0", new Float32Array(4));
    expect(contrast(readable(light, light, 4.5, new Float32Array(4)), light)).toBeGreaterThanOrEqual(4.5);
  });
  it("make sung words stand out from the others when only lightness could", () => {
    const text = parseHex("#ffffff", new Float32Array(4));
    const grey = parseHex("#8a8a8a", new Float32Array(4));
    const lit = apart(Float32Array.from(grey), text, 0.62, ground);
    expect(lit[0]).toBeGreaterThan(grey[0]);
    // A color with a hue is left as it is.
    const orange = parseHex("#ff7a30", new Float32Array(4));
    expect([...apart(Float32Array.from(orange), text, 0.62, ground)]).toEqual([...orange]);
  });
});

describe("covers", () => {
  it("are averaged without losing light at the edges", () => {
    const size = 8;
    const from = new Float32Array(size * size * 4).fill(100);
    const to = new Float32Array(from.length);
    averaged(from, to, size, 2, true);
    for (let i = 0; i < to.length; i += 4) expect(to[i]).toBeCloseTo(100);
  });
  it("of any brightness end up about equally bright", () => {
    const goal = goalOf(0.5);
    const light = exposure({ mean: 0.8, light: 0.95 }, goal, { power: 1, factor: 1 });
    const dark = exposure({ mean: 0.01, light: 0.03 }, goal, { power: 1, factor: 1 });
    expect(light.factor * 0.95 ** light.power).toBeLessThan(0.95);
    expect(dark.factor).toBeGreaterThan(1);
    expect(light.power).toBeGreaterThanOrEqual(1);
    const pixels = new Uint8ClampedArray([250, 240, 230, 255, 10, 10, 10, 255]);
    gradePixels(pixels, light, 255, 1);
    expect(pixels[0]).toBeLessThan(250);
    expect(pixels[4]).toBeLessThanOrEqual(10);
  });
  it("made up for songs without one are always the same for the same song", () => {
    const a = dice(42);
    const b = dice(42);
    const values = Array.from({ length: 50 }, () => a());
    expect(values).toEqual(Array.from({ length: 50 }, () => b()));
    expect(values.every((v) => v >= 0 && v < 1)).toBe(true);
    expect(new Set(values).size).toBe(50);
  });
});

describe("the cover layer's shapes", () => {
  it("make room for the tone arm and the sleeve", () => {
    expect(extent("square", false).width).toBe(2);
    expect(extent("vinyl", true).width).toBeGreaterThan(2);
    expect(extent("record", false).width).toBeGreaterThan(extent("vinyl", true).width - 0.5);
    const region = { ...newRegion(), width: 800, height: 400 };
    const layout = layoutOf("vinyl", true, 0.8, region, { x: 0, y: 0, half: 0 });
    expect(layout.half).toBeCloseTo(160);
    expect(layout.x + layout.half * (PIVOT.x + 0.2)).toBeLessThanOrEqual(800);
  });
  it("go round the edge of a rounded square, outwards", () => {
    const out = [0, 0, 0, 0];
    edgeAt(0, 0.3, out);
    expect(out).toEqual([0, -1, 0, -1]);
    edgeAt(1, 0.3, out);
    expect(out[0]).toBeCloseTo(0);
    expect(out[1]).toBeCloseTo(1);
    edgeAt(0.5, 1, out);
    expect(out[0]).toBeCloseTo(1);
    expect(out[1]).toBeCloseTo(0);
  });
  it("move the tone arm inwards through the song, and keep it on the record", () => {
    const start = armAngle(0);
    const end = armAngle(1);
    expect(Number.isFinite(armAngle(-1))).toBe(true);
    const needle = (a: number) => Math.hypot(PIVOT.x + Math.cos(a) * ARM, PIVOT.y + Math.sin(a) * ARM);
    expect(needle(start)).toBeCloseTo(0.94);
    expect(needle(end)).toBeCloseTo(0.5);
  });
  it("let bars fall like something heavy, and rise at once", () => {
    const drops = new Drops(2, 0.5);
    drops.step([1, 0.5], 0.016);
    expect([...drops.levels]).toEqual([1, 0.5]);
    drops.step([0, 0], 0.1);
    expect(drops.levels[0]).toBeLessThan(1);
    for (let i = 0; i < 20; i += 1) drops.step([0, 0], 0.1);
    expect([...drops.levels]).toEqual([0, 0]);
  });
  it("take a record into its sleeve and out again at a change", () => {
    const way = { out: 0, change: 0 };
    expect(sleeveWay(0, way)).toEqual({ out: 1, change: 0 });
    expect(sleeveWay(0.5, way).out).toBeCloseTo(0);
    expect(sleeveWay(1, way)).toEqual({ out: 1, change: 1 });
  });
});

describe("lyrics", () => {
  const lines = [
    { start_ms: 1000, text: "first line", words: [{ start_ms: 1000, end_ms: 1400, text: "first " }, { start_ms: 1500, end_ms: 2000, text: "line" }] },
    { start_ms: 3000, text: "" },
    { start_ms: 20_000, text: "after a long pause", estimated: true, words: [{ start_ms: 20_000, text: "after " }, { start_ms: 20_400, text: "a " }, { start_ms: 20_600, text: "long " }, { start_ms: 21_000, end_ms: 22_000, text: "pause" }] },
    { start_ms: 20_000, text: "second voice" },
  ];
  it("know their words, quiet stretches and lines sung together", () => {
    const { items, estimated } = modelOf(lines);
    expect(estimated).toBe(true);
    // A second before the first line is no pause; nearly twenty after it are.
    expect(items.map((i) => i.kind)).toEqual(["line", "gap", "line"]);
    expect(items[0].words.map((w) => items[0].text.slice(w.from, w.to))).toEqual(["first ", "line"]);
    expect(items[2].text).toBe("after a long pause\nsecond voice");
    // A word without an end lasts until the next one.
    expect(items[2].words[0].end).toBeCloseTo(20.4);
    expect(items[1].start).toBeCloseTo(2);
  });
  it("answer which line is sung, and how much of a word", () => {
    const { items } = modelOf(lines);
    expect(itemAt(items, -1)).toBe(-1);
    expect(itemAt(items, 1.2)).toBe(0);
    expect(itemAt(items, 10)).toBe(1);
    expect(lineFrom(items, 1)).toBe(2);
    expect(lineFrom(items, 3)).toBe(-1);
    const word = items[0].words[1];
    expect(sungOf(word, 1.75)).toBeCloseTo(0.5);
    expect(sungOf(word, 0)).toBe(0);
    expect(sungOf(word, 9)).toBe(1);
  });
  it("in large words break into rows of about the same length, never inside a word", () => {
    const pieces = breakable("every window keeps a little of the sun");
    const rows = posterRows(pieces);
    expect(rows.length).toBeGreaterThan(1);
    expect(rows[0].from).toBe(0);
    expect(rows.at(-1)!.to).toBe(pieces.join("").length);
    for (let i = 1; i < rows.length; i += 1) expect(rows[i].from).toBe(rows[i - 1].to);
    expect(posterRows(["one"])).toEqual([{ from: 0, to: 3 }]);
  });
  it("without timing go into pages that end between verses", () => {
    const plain = "a\nb\nc\n\nd\ne\n\nf\ng\nh\ni";
    const pages = pagesOf(plain, 6, (line) => [line]);
    expect(pages[0].split("\n")).toEqual(["a", "b", "c", "\u200b", "d", "e"]);
    expect(pages[1].split("\n")).toEqual(["f", "g", "h", "i"]);
    // A verse longer than a page goes on on the next.
    expect(pagesOf("1\n2\n3\n4\n5", 2, (l) => [l])).toEqual(["1\n2", "3\n4", "5"]);
  });
});

describe("videos", () => {
  it("stand whole in their place, leaning where it leans", () => {
    const box = wholeIn({ x: 0, y: 0, width: 1000, height: 400, alignX: -1, alignY: 0 }, 16 / 9, 1, { x: 0, y: 0, width: 0, height: 0 });
    expect(box.height).toBeCloseTo(400);
    expect(box.x).toBe(0);
    expect(box.width).toBeCloseTo((400 * 16) / 9);
  });
  it("fill a box by cutting off what sticks out", () => {
    const crop = cropFor(16 / 9, 1, 1, { x: 0, y: 0, width: 0, height: 0 });
    expect(crop.height).toBe(1);
    expect(crop.width).toBeCloseTo(9 / 16);
    expect(crop.x).toBeCloseTo((1 - 9 / 16) / 2);
    expect(cropFor(1, 1, 2, crop)).toEqual({ x: 0.25, y: 0.25, width: 0.5, height: 0.5 });
  });
});

describe("text about the song", () => {
  const media = { track: { id: "t", title: "Night Drive", artist: "The Band", album: null, durationS: 200, year: 2024 }, next: { title: "Morning", artist: "Them" } };
  it("fills in fields, leaves unknown ones, and says nothing rather than half", () => {
    expect(filledIn("{title} by {artist} ({year})", media)).toBe("Night Drive by The Band (2024)");
    expect(filledIn("Next: {next}", media)).toBe("Next: Morning · Them");
    expect(filledIn("{album}", media)).toBe("");
    expect(filledIn("{nothing} here", media)).toBe("{nothing} here");
    expect(filledIn("by {artist}", { track: null, next: null })).toBe("");
  });
  it("writes times of songs and of the day", () => {
    expect(clockOf(187)).toBe("3:07");
    expect(clockOf(3723)).toBe("1:02:03");
    expect(clockOf(Number.NaN)).toBe("0:00");
    const at = new Date(2026, 11, 21, 21, 5, 9);
    expect(timeParts(at, "h24", false, "en-GB")).toEqual({ time: "21:05", half: "" });
    expect(timeParts(at, "h12", true, "en-US")).toEqual({ time: "9:05:09", half: "PM" });
  });
  it("comes and goes when a song starts, and dims at night", () => {
    expect(presence("always", 100, 8)).toBe(1);
    expect(presence("change", 3, 8)).toBe(1);
    expect(presence("change", 20, 8)).toBe(0);
    expect(nightLight(13, 0.4)).toBe(1);
    expect(nightLight(23, 0.4)).toBeCloseTo(0.6);
    expect(nightLight(3, 0.4)).toBeCloseTo(0.6);
    expect(nightLight(7, 0.4)).toBe(1);
  });
});

/**
 * The layers that show the song (covers, text, lyrics, videos, images) in a running stage: every style on both ways of
 * drawing, with a cover and without, through a change of song, a pause and a seek, and nothing left afterwards.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fakeCanvases, StageBench, type FakeCanvases } from "../render/testing";
import type { MediaLyricsLine, StageMedia } from "../render/types";
import type { Backend } from "../scene/types";

let canvases: FakeCanvases;
let benches: StageBench[] = [];

beforeEach(() => {
  canvases = fakeCanvases();
});
afterEach(() => {
  for (const b of benches) b.stage.dispose();
  benches = [];
  canvases.restore();
  vi.useRealTimers();
});

function bench(backend: Backend): StageBench {
  const made = new StageBench({ backend, quality: "high" });
  benches.push(made);
  return made;
}

const doc = (layers: unknown[]) => ({ format: "sonara.visualizer.preset", version: 1, meta: { name: "Test" }, scene: { layers } });

function picture(size = 64): HTMLCanvasElement {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  return canvas;
}

function lines(from: number): MediaLyricsLine[] {
  const texts = ["Slow light is falling on the harbor", "every window keeps a little of the sun", "שלום לך עולם", "東京の夜はとても静かです。"];
  const out: MediaLyricsLine[] = [];
  for (let i = 0; i < 12; i += 1) {
    const text = texts[i % texts.length];
    const start = from + i * 2500 + (i === 6 ? 9000 : 0);
    const words = text.split(/(?<= )/).map((w, k) => ({ start_ms: start + k * 300, end_ms: start + k * 300 + 280, text: w }));
    out.push({ start_ms: start, end_ms: null, text, words: i % 3 === 2 ? null : words, estimated: i === 4 });
  }
  return out;
}

function song(n: number, artwork: StageMedia["artwork"]): Partial<StageMedia> {
  return {
    track: { id: `track-${n}`, title: n % 2 ? "Night Drive" : "A title long enough to need two rows somewhere", artist: "The Band", album: "Album", durationS: 240, year: 2024, genre: "Pop" },
    next: { title: "Next one", artist: "Them" },
    artwork,
    artworkUrl: artwork ? "/cover.jpg" : null,
    lyrics: { synced: true, lines: lines(500), plain: null, offsetMs: 0, credit: "Lyrics: lrc.red" },
    insets: { top: 0, right: 0, bottom: 0.1, left: 0 },
    image: () => Promise.resolve(picture(32) as unknown as ImageBitmap),
  };
}

/** Shows a layer through 100 frames, a change of song, a pause, another size, and closes. */
async function run(backend: Backend, layer: Record<string, unknown>, media: Partial<StageMedia> = song(1, picture())) {
  const b = bench(backend);
  b.stage.setMedia(media);
  const result = await b.stage.show(doc([{ id: "under", type: "backdrop" }, { id: "it", ...layer }]));
  expect(result).toMatchObject({ shown: true, notes: [], problems: [] });
  b.frames(100);
  b.stage.setMedia(song(2, media.artwork ? picture(48) : null));
  b.frames(80);
  b.clock.time = 30;
  b.frames(20);
  b.clock.isPlaying = false;
  b.frames(150);
  b.resize(360, 640);
  b.frames(5);
  expect(b.stage.status.problems).toEqual([]);
  if (backend === "webgl2") expect(canvases.gl[0].draws).toBeGreaterThan(100);
  b.stage.dispose();
  for (const { alive } of canvases.gl) expect([...alive]).toEqual([]);
  expect(b.asked).toBe(0);
  expect(b.container.childNodes).toHaveLength(0);
}

const BACKENDS: Backend[] = ["webgl2", "canvas2d"];

describe("covers", () => {
  for (const backend of BACKENDS) {
    for (const style of ["square", "circle", "vinyl", "record", "cd"])
      it(`${style} with ${backend}`, () => run(backend, { type: "artwork", params: { style, ring: "bars", glow: 0.5, reflection: 0.4, label: 0.5, arm: true, tilt: 0.5 } }));
    for (const change of ["fade", "flip", "slide", "pieces"])
      it(`change by ${change} with ${backend}, and without a cover`, async () => {
        await run(backend, { type: "artwork", params: { style: "square", change, pieces: 6, ring: "line" } });
        await run(backend, { type: "artwork", params: { style: "circle", change } }, song(3, null));
      });
    it(`stand still when asked, with ${backend}`, () => run(backend, { type: "artwork", params: { style: "vinyl", still: true, pulse: 1, turn: 1 } }));
  }
});

describe("text", () => {
  for (const backend of BACKENDS) {
    for (const content of ["title", "artist", "album", "year", "genre", "next", "own"])
      it(`${content} with ${backend}`, () => run(backend, { type: "text", params: { content, text: "{title} · {artist}", plate: 0.5, change: "rise", upper: content === "own" } }));
    it(`the song's block with ${backend}`, () => run(backend, { type: "track-info", params: { when: "change", stay: 2, cover: true, progress: true, plate: 0.4 } }));
    it(`a clock with ${backend}`, () => run(backend, { type: "clock", params: { seconds: true, date: true, format: "h12" } }));
    it(`an image with ${backend}`, () => run(backend, { type: "image", params: { image: "asset:5f0e5a8e-6c1a-4b7e-9a51-2d4f3c1b0a99" } }));
  }
});

describe("lyrics", () => {
  for (const backend of BACKENDS) {
    for (const style of ["scroll", "karaoke", "lines", "float", "big", "subtitle", "space"])
      it(`${style} with ${backend}`, () => run(backend, { type: "lyrics", params: { style, plate: 0.4, glow: 0.5 } }));
    it(`without timing, as pages, with ${backend}`, () => run(backend, { type: "lyrics" }, { ...song(1, null), lyrics: { synced: false, lines: [], plain: "a line\nanother line\n\nthe next verse\nand more", offsetMs: 0, credit: null } }));
    it(`without any, with ${backend}`, () => run(backend, { type: "lyrics", params: { style: "karaoke" } }, { ...song(1, picture()), lyrics: null }));
  }
});

describe("videos", () => {
  function video(ready: boolean) {
    const element = document.createElement("video");
    Object.defineProperties(element, {
      readyState: { value: ready ? 4 : 0 },
      videoWidth: { value: ready ? 1280 : 0 },
      videoHeight: { value: ready ? 720 : 0 },
    });
    const touched: string[] = [];
    element.play = () => (touched.push("play"), Promise.resolve());
    element.pause = () => void touched.push("pause");
    for (const key of ["currentTime", "muted", "volume", "playbackRate", "src"])
      Object.defineProperty(element, key, { get: () => 0, set: () => void touched.push(key) });
    return { element, touched };
  }
  for (const backend of BACKENDS) {
    for (const ready of [true, false])
      it(`${ready ? "copy the page's video" : "show their alternative while there is none"} with ${backend}, and never touch it`, async () => {
        const { element, touched } = video(ready);
        await run(backend, { type: "video", params: { fit: ready ? "whole" : "fill", around: 0.8, feather: 0.4, without: "cover" } }, { ...song(1, picture()), video: element });
        expect(touched).toEqual([]);
      });
  }
});

describe("at rest", () => {
  it("draws again after a seek while paused", async () => {
    vi.useFakeTimers();
    const b = bench("webgl2");
    b.stage.setMedia(song(1, null));
    await b.stage.show(doc([{ id: "words", type: "lyrics", params: { style: "karaoke" } }]));
    b.frames(30);
    b.clock.isPlaying = false;
    b.frames(400);
    expect(b.asked).toBe(0);
    const { draws } = canvases.gl[0];
    vi.advanceTimersByTime(1000);
    expect(b.asked).toBe(0);
    b.clock.time = 20;
    vi.advanceTimersByTime(500);
    expect(b.asked).toBe(1);
    b.frames(10);
    expect(canvases.gl[0].draws).toBeGreaterThan(draws);
  });

  it("lets a clock go on while paused", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 11, 21, 21, 5, 0));
    const b = bench("canvas2d");
    await b.stage.show(doc([{ id: "time", type: "clock" }]));
    b.clock.isPlaying = false;
    b.frames(400);
    expect(b.asked).toBe(0);
    vi.advanceTimersByTime(30_000);
    expect(b.asked).toBe(0);
    vi.advanceTimersByTime(40_000);
    expect(b.asked).toBe(1);
  });
});

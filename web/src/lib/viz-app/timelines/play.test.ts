import { describe, expect, it, vi } from "vitest";
import { emptyTimeline, setKey, addTrack } from "./edit";
import { choosePreset, presetKeyTime, TimelinePlayback, timelinePresetAt, whyTimeline } from "./play";
import type { TrackTimelines, VizTimelineDetail } from "./api";

const A = "00000000-0000-4000-8000-00000000000a";
const B = "00000000-0000-4000-8000-00000000000b";
const T1 = "00000000-0000-4000-8000-000000000001";
const T2 = "00000000-0000-4000-8000-000000000002";

function withPresets(...keys: [number, string][]) {
  const made = addTrack(emptyTimeline("Night", { duration: 200 }), "preset")!;
  let doc = made.doc;
  for (const [time, value] of keys) doc = setKey(doc, made.id, { time, value, ease: "hold" })!.doc;
  return doc;
}

function detail(id: string, version = 1, mine = true): VizTimelineDetail {
  return { id, name: `Timeline ${id.slice(-1)}`, mine, shared_by: mine ? null : "Sam", version, document: withPresets([10, "builtin:halo"]), presets: [] } as unknown as VizTimelineDetail;
}

function fakeApi(answers: TrackTimelines[]) {
  return {
    forTracks: vi.fn(async (ids: readonly string[]) => ({ items: answers.filter((a) => ids.includes(a.track_id)) })),
    get: vi.fn(async (id: string) => detail(id, 1, id === T1)),
  };
}

describe("which preset shows", () => {
  it("puts the person's choice first, then the timeline, a rule, the rotation and the default", () => {
    const fallback = "builtin:aurora";
    expect(choosePreset({ person: "builtin:vinyl", timeline: { ref: "builtin:halo", name: "N", position: 3 }, rule: { ref: "builtin:minimal" }, rotation: "builtin:cinema", fallback })).toEqual({ ref: "builtin:vinyl", cause: "person" });
    expect(choosePreset({ timeline: { ref: "builtin:halo", name: "N", position: 3 }, rule: { ref: "builtin:minimal" }, rotation: "builtin:cinema", fallback })).toEqual({ ref: "builtin:halo", cause: "timeline" });
    expect(choosePreset({ timeline: { ref: null, name: "N", position: 3 }, rule: { ref: "builtin:minimal" }, fallback })).toEqual({ ref: "builtin:minimal", cause: "rule" });
    expect(choosePreset({ rotation: "builtin:cinema", fallback })).toEqual({ ref: "builtin:cinema", cause: "rotation" });
    expect(choosePreset({ fallback })).toEqual({ ref: fallback, cause: "default" });
  });

  it("reads the preset track by position, and says why", () => {
    const doc = withPresets([10, "builtin:halo"], [60, "builtin:vinyl"]);
    expect(timelinePresetAt(doc, 5)).toBeNull();
    expect(timelinePresetAt(doc, 10)).toBe("builtin:halo");
    expect(timelinePresetAt(doc, 75)).toBe("builtin:vinyl");
    expect(presetKeyTime(doc, 75)).toBe(60);
    expect(whyTimeline({ name: "Night", mine: true, sharedBy: null, chosen: false }, 60)).toContain("Your timeline “Night”");
    expect(whyTimeline({ name: "Night", mine: false, sharedBy: "Sam", chosen: true }, null)).toContain("that Sam shares");
  });
});

describe("TimelinePlayback", () => {
  it("asks once for the queue, loads what plays and keeps shared ones as offers", async () => {
    const api = fakeApi([
      { track_id: T1, plays: A, timelines: [{ id: A, name: "Mine", mine: true, shared_by: null, enabled: true, needs_check: false, version: 1, updated_at: "" }] },
      { track_id: T2, plays: null, timelines: [{ id: B, name: "Theirs", mine: false, shared_by: "Sam", enabled: true, needs_check: false, version: 1, updated_at: "" }] },
    ]);
    const playback = new TimelinePlayback({ api });
    await playback.prepare([T1, T2, T1]);
    expect(api.forTracks).toHaveBeenCalledTimes(1);
    expect(api.forTracks.mock.calls[0][0]).toEqual([T1, T2]);
    expect(playback.forTrack(T1)?.id).toBe(A);
    expect(playback.forTrack(T2)).toBeNull();
    expect(playback.offered(T2).map((t) => t.id)).toEqual([B]);
    // Fresh answers aren't asked for again.
    await playback.prepare([T1, T2]);
    expect(api.forTracks).toHaveBeenCalledTimes(1);
  });

  it("plays a shared one only when it is chosen, and goes back", async () => {
    const api = fakeApi([{ track_id: T2, plays: null, timelines: [{ id: B, name: "Theirs", mine: false, shared_by: "Sam", enabled: true, needs_check: false, version: 1, updated_at: "" }] }]);
    const playback = new TimelinePlayback({ api });
    await playback.prepare([T2]);
    const pick = await playback.choose(T2, B);
    expect(pick).toMatchObject({ id: B, chosen: true, mine: false, sharedBy: "Sam" });
    playback.unchoose(T2);
    expect(playback.forTrack(T2)).toBeNull();
  });

  it("never throws into the player when the server can't answer", async () => {
    const api = { forTracks: vi.fn(async () => Promise.reject(new Error("offline"))), get: vi.fn(async () => Promise.reject(new Error("offline"))) };
    const playback = new TimelinePlayback({ api });
    await expect(playback.prepare([T1])).resolves.toBeUndefined();
    expect(playback.forTrack(T1)).toBeNull();
  });

  it("asks again after a change arrives", async () => {
    const api = fakeApi([{ track_id: T1, plays: A, timelines: [] }]);
    const playback = new TimelinePlayback({ api });
    const changed = vi.fn();
    playback.onChange(changed);
    await playback.prepare([T1]);
    playback.invalidate(A);
    await playback.prepare([T1]);
    expect(api.forTracks).toHaveBeenCalledTimes(2);
    expect(api.get).toHaveBeenCalledTimes(2);
    expect(changed).toHaveBeenCalled();
  });
});

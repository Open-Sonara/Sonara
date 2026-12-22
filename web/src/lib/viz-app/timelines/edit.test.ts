import { describe, expect, it } from "vitest";
import { normalizeTimeline } from "@/lib/visualizer/scene/normalize";
import {
  acceptProposals,
  addMarker,
  addTrack,
  choiceAt,
  emptyTimeline,
  fitLength,
  formatTime,
  isAccepted,
  keyCount,
  nextBeat,
  parseTime,
  removeKey,
  removeMarker,
  setKey,
  setTrackTarget,
  shiftAll,
  snapToBeat,
  TIMELINE_LIMITS,
  updateKey,
  updateMarker,
} from "./edit";

const song = () => emptyTimeline("Night drive", { title: "Night Drive", artist: "The Band", duration: 200 });

describe("markers", () => {
  it("are the person's, sorted, with free ids within the song", () => {
    let doc = song();
    doc = addMarker(doc, { time: 60, kind: "drop", label: "There" })!.doc;
    const second = addMarker(doc, { time: 10, end: 400, kind: "drop", label: "  Again  " })!;
    doc = second.doc;
    expect(doc.markers.map((m) => [m.id, m.time, m.end, m.label, m.basis])).toEqual([
      ["drop-2", 10, 200, "Again", "person"],
      ["drop", 60, undefined, "There", "person"],
    ]);
    expect(second.id).toBe("drop-2");
  });

  it("an estimated one becomes the person's when it is changed, and stays when nothing changes", () => {
    const doc = acceptProposals(song(), [{ id: "estimated-1", time: 0, end: 15, kind: "quiet", label: "Quiet part", basis: "estimated" }]);
    expect(doc.markers[0].basis).toBe("estimated");
    expect(updateMarker(doc, "estimated-1", { label: "Quiet part" })).toBe(doc);
    const moved = updateMarker(doc, "estimated-1", { time: 1.5 });
    expect(moved.markers[0]).toMatchObject({ time: 1.5, end: 15, basis: "person" });
    expect(removeMarker(moved, "estimated-1").markers).toEqual([]);
  });

  it("proposals are taken once, with ids that don't collide with the person's", () => {
    let doc = addMarker(song(), { time: 5, kind: "custom", label: "Mine" })!.doc;
    doc = { ...doc, markers: [{ ...doc.markers[0], id: "estimated-1" }] };
    const proposal = { id: "estimated-1", time: 54.51, end: 67.5, kind: "energy", label: "Gets louder", basis: "estimated" as const };
    const once = acceptProposals(doc, [proposal]);
    expect(once.markers.map((m) => m.id)).toEqual(["estimated-1", "estimated-1-2"]);
    expect(isAccepted(once, proposal)).toBe(true);
    expect(acceptProposals(once, [proposal])).toBe(once);
  });

  it("stop at 200", () => {
    let doc = song();
    for (let i = 0; i < TIMELINE_LIMITS.markers; i += 1) doc = addMarker(doc, { time: i / 2, kind: "custom", label: "" })!.doc;
    expect(addMarker(doc, { time: 1, kind: "custom", label: "" })).toBeNull();
    expect(acceptProposals(doc, [{ id: "x", time: 3, kind: "quiet", label: "", basis: "estimated" }])).toBe(doc);
  });
});

describe("tracks and keys", () => {
  it("one track a target, keys sorted and one a time, choices always hold", () => {
    const made = addTrack(song(), "preset")!;
    expect(addTrack(made.doc, "preset")).toBeNull();
    let doc = setKey(made.doc, made.id, { time: 60, value: "builtin:aurora", ease: "linear" })!.doc;
    doc = setKey(doc, made.id, { time: 0, value: "builtin:pulse", ease: "linear" })!.doc;
    doc = setKey(doc, made.id, { time: 60, value: "builtin:ocean", ease: "linear" })!.doc;
    expect(doc.tracks[0].keys).toEqual([
      { time: 0, value: "builtin:pulse", ease: "hold" },
      { time: 60, value: "builtin:ocean", ease: "hold" },
    ]);
    expect(choiceAt(doc.tracks[0], 59.9)).toBe("builtin:pulse");
    expect(choiceAt(doc.tracks[0], 300)).toBe("builtin:ocean");
  });

  it("moving a key onto another replaces it, and its new place is returned", () => {
    const made = addTrack(song(), "scene.speed")!;
    let doc = made.doc;
    for (const [time, value] of [[0, 0.5], [30, 1], [60, 2]] as const) doc = setKey(doc, made.id, { time, value, ease: "linear" })!.doc;
    const moved = updateKey(doc, made.id, 0, { time: 45 });
    expect(moved.doc.tracks[0].keys.map((k) => k.time)).toEqual([30, 45, 60]);
    expect(moved.index).toBe(1);
    const onto = updateKey(moved.doc, made.id, 1, { time: 60, ease: "ease" });
    expect(onto.doc.tracks[0].keys).toEqual([
      { time: 30, value: 1, ease: "linear" },
      { time: 60, value: 0.5, ease: "ease" },
    ]);
    expect(removeKey(onto.doc, made.id, 0).tracks[0].keys).toHaveLength(1);
    expect(keyCount(onto.doc)).toBe(2);
  });

  it("another target keeps numbers for numbers and forgets them for choices", () => {
    const made = addTrack(song(), "scene.speed")!;
    const doc = setKey(made.doc, made.id, { time: 1, value: 2, ease: "linear" })!.doc;
    expect(setTrackTarget(doc, made.id, "palette.shift").tracks[0].keys).toHaveLength(1);
    expect(setTrackTarget(doc, made.id, "palette").tracks[0]).toMatchObject({ target: "palette", keys: [] });
  });
});

describe("moving everything", () => {
  it("shifts markers and keys, holds them inside the song, and keeps one key a time", () => {
    const made = addTrack(addMarker(song(), { time: 1, end: 199, kind: "intro", label: "" })!.doc, "scene.speed")!;
    let doc = setKey(made.doc, made.id, { time: 0, value: 1, ease: "linear" })!.doc;
    doc = setKey(doc, made.id, { time: 0.2, value: 2, ease: "linear" })!.doc;
    const earlier = shiftAll(doc, -0.5);
    expect(earlier.markers[0]).toMatchObject({ time: 0.5, end: 198.5 });
    expect(earlier.tracks[0].keys).toEqual([{ time: 0, value: 2, ease: "linear" }]);
    const later = shiftAll(doc, 2);
    expect(later.markers[0]).toMatchObject({ time: 3, end: 200 });
    expect(shiftAll(doc, 0)).toBe(doc);
  });

  it("fits another length", () => {
    const doc = addMarker(song(), { time: 190, end: 199, kind: "outro", label: "" })!.doc;
    const shorter = fitLength(doc, 180);
    expect(shorter.recording.duration).toBe(180);
    expect(shorter.markers[0]).toEqual({ id: "outro", time: 180, kind: "outro", label: "", basis: "person" });
  });

  it("what the editor makes is what the engine reads", () => {
    const made = addTrack(addMarker(song(), { time: 12.3456, kind: "drop", label: "Here" })!.doc, "layers.bars.params.gap")!;
    const doc = setKey(made.doc, made.id, { time: 3, value: 0.25, ease: "smoothstep" })!.doc;
    const read = normalizeTimeline(JSON.parse(JSON.stringify(doc)));
    expect("doc" in read && read.doc).toEqual({ ...doc, markers: [{ ...doc.markers[0], time: 12.346 }] });
    expect("notes" in read && read.notes).toEqual([]);
  });
});

describe("beats and times", () => {
  const beats = [0.5, 1, 1.5, 2];
  it("snaps within the tolerance only", () => {
    expect(snapToBeat(1.09, beats, 0.1)).toBe(1);
    expect(snapToBeat(1.2, beats, 0.1)).toBe(1.2);
    expect(snapToBeat(1.26, beats, 0.3)).toBe(1.5);
    expect(snapToBeat(1, [], 1)).toBe(1);
  });
  it("finds the next beat either way", () => {
    expect(nextBeat(1, beats, 1)).toBe(1.5);
    expect(nextBeat(1, beats, -1)).toBe(0.5);
    expect(nextBeat(2, beats, 1)).toBe(2);
  });
  it("reads and writes times", () => {
    expect(formatTime(65.2)).toBe("1:05.2");
    expect(formatTime(5)).toBe("0:05");
    expect(formatTime(59.999)).toBe("1:00");
    expect(parseTime("1:05.2")).toBe(65.2);
    expect(parseTime("65,25 s")).toBe(65.25);
    expect(parseTime("0:01:05")).toBe(65);
    expect(parseTime("1:75")).toBeNull();
    expect(parseTime("soon")).toBeNull();
  });
});

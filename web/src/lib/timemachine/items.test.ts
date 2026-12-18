import { beforeEach, describe, expect, it, vi } from "vitest";
import { tmItem, tmReference, tmTrack } from "@/components/timemachine/shared/test-fixtures";
import {
  evidenceKindLabels,
  evidenceSummary,
  isSuggestion,
  leftOutText,
  playableTracks,
  playItems,
  playItemsNext,
  queueItems,
  referenceCount,
  referenceReason,
  substitutionNote,
  timeMachineContext,
  type TimeMachineItem,
} from "./items";

const { play, toast } = vi.hoisted(() => ({
  play: { playTracks: vi.fn(() => true), playNextTracks: vi.fn(), addTracksToQueue: vi.fn() },
  toast: { error: vi.fn(), info: vi.fn(), success: vi.fn() },
}));
vi.mock("@/lib/library/play", () => play);
vi.mock("sonner", () => ({ toast }));

const item = tmItem;
const reference = tmReference;
const track = (id: string) => tmTrack(id);

beforeEach(() => {
  for (const fn of [...Object.values(play), ...Object.values(toast)]) fn.mockClear();
});

describe("time machine items", () => {
  it("plays only the playable items, in order with repeats, in the client-only timemachine context", () => {
    const items = [item(0), reference(1), item(2), item(3, { key: "t:t0", track: track("t0") })];
    expect(playableTracks(items).map((t) => t.id)).toEqual(["t0", "t2", "t0"]);
    expect(referenceCount(items)).toBe(1);
    expect(playItems(items, undefined, { contextId: "mix:1" })).toBe(true);
    expect(play.playTracks).toHaveBeenCalledWith(playableTracks(items), 0, { context: { type: "timemachine", id: "mix:1" }, shuffle: undefined });
    expect(timeMachineContext(null)).toEqual({ type: "timemachine", id: null });
  });

  it("starts at an item by position or key, and after a reference at the next playable item", () => {
    const items = [item(0), reference(1), item(2), item(3)];
    playItems(items, 3);
    expect(play.playTracks).toHaveBeenLastCalledWith(expect.any(Array), 2, expect.anything());
    playItems(items, "t:t2");
    expect(play.playTracks).toHaveBeenLastCalledWith(expect.any(Array), 1, expect.anything());
    playItems(items, 1); // the reference: start with the next playable one
    expect(play.playTracks).toHaveBeenLastCalledWith(expect.any(Array), 1, expect.anything());
    playItems(items, "t:missing", { shuffle: true });
    expect(play.playTracks).toHaveBeenLastCalledWith(expect.any(Array), 0, expect.objectContaining({ shuffle: true }));
  });

  it("says so instead of playing or queueing when nothing can be played", () => {
    const items = [reference(0), reference(1, "file_missing")];
    expect(playItems(items)).toBe(false);
    expect(queueItems(items)).toBe(false);
    expect(playItemsNext(items)).toBe(false);
    expect(play.playTracks).not.toHaveBeenCalled();
    expect(play.addTracksToQueue).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith("None of these recordings can be played now.");
    queueItems([item(0), reference(1)]);
    expect(play.addTracksToQueue).toHaveBeenCalledWith([expect.objectContaining({ id: "t0" })], { kind: "time_machine" });
    playItemsNext([item(0)]);
    expect(play.playNextTracks).toHaveBeenCalledWith([expect.objectContaining({ id: "t0" })], { kind: "time_machine" });
  });

  it("names why a reference can't play, in the API's words first", () => {
    expect(referenceReason(item(0))).toBeNull();
    expect(referenceReason(reference(0, "file_missing"))).toBe("The file is missing");
    const labelled = reference(0, "deleted");
    labelled.reference!.reason_label = "Deleted from your library";
    expect(referenceReason(labelled)).toBe("Deleted from your library");
    expect(referenceReason(reference(0, "something_new"))).toBe("Can’t be played now");
    expect(leftOutText(0)).toBe("");
    expect(leftOutText(1)).toBe("1 recording that can’t be played now was left out.");
    expect(leftOutText(1200)).toBe("1,200 recordings that can’t be played now were left out.");
  });

  it("shows a substitution note only when another recording plays, unless asked for every one", () => {
    const same = item(0, { substitution: { mode: "equivalent", track_id: "t0", reason: "Same recording, any available file" } });
    const approved = item(1, { key: "t:gone", substitution: { mode: "related_approved", track_id: "t1", reason: "A version you approved to play instead: Live" } });
    expect(substitutionNote(same)).toBeNull();
    expect(substitutionNote(same, "all")).toBe("Same recording, any available file");
    expect(substitutionNote(approved)).toBe("A version you approved to play instead: Live");
    expect(substitutionNote(approved, "none")).toBeNull();
    expect(substitutionNote(item(2, { key: "t:x", substitution: { mode: "exact", track_id: "t2", reason: "" } }))).toBe("Same recording, current file");
  });

  it("labels suggestions and evidence in plain words", () => {
    const suggestion = item(0, { kind: "recommendation", evidence: { kinds: ["recommended"], reason: "Released in 2019 by Artist, after your 2018 favorites" } });
    expect(isSuggestion(suggestion)).toBe(true);
    expect(isSuggestion(item(1, { evidence: { kinds: ["owned", "recommended"] } }))).toBe(true);
    expect(isSuggestion(item(2))).toBe(false);
    expect(evidenceSummary(suggestion)).toBe("Released in 2019 by Artist, after your 2018 favorites");
    expect(evidenceKindLabels(item(3, { evidence: { kinds: ["played", "playlist", "rating"] } }))).toEqual(["Played", "In a playlist", "Your rating today"]);

    expect(evidenceSummary(item(4, { evidence: { kinds: ["played"], plays: 42 } }), { period: "2019" })).toBe("Played 42 times in 2019");
    expect(evidenceSummary(item(5, { evidence: { kinds: ["played"], plays: 1, reason: "most_played", reason_label: "Among your most played then" } }))).toBe("Among your most played then · Played once");
    expect(evidenceSummary(item(6, { evidence: { kinds: ["aggregate"], plays: 300 } }))).toBe("300 plays in imported totals (no dates)");
    const first = { ...item(7), first_known: { day: "2019-05-03", precision: "day", at: null } } as TimeMachineItem;
    expect(evidenceSummary(first)).toMatch(/^First known listen: /);
    expect(evidenceSummary(item(8, { evidence: { kinds: ["played"], plays: 12, last_played_on: "2016-03-01" } }))).toMatch(/^Played 12 times · Last played /);
    expect(evidenceSummary(item(9, { evidence: { kinds: ["playlist"], index: 3 } }))).toBeNull();
  });
});

import { beforeEach, describe, expect, it, vi } from "vitest";
import { blendItem, blendReference, blendTrack } from "./fixtures";
import { blendContext, hiddenText, isPlayableItem, leftOutText, playableTracks, playItems, playItemsNext, queueItems, skippedText, substituteNote, unplayableCount, unplayableReason } from "./items";

const { play, next, queue, toast } = vi.hoisted(() => ({ play: vi.fn(() => true), next: vi.fn(), queue: vi.fn(), toast: { error: vi.fn() } }));

vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/library/play", () => ({ playTracks: play, playNextTracks: next, addTracksToQueue: queue }));

beforeEach(() => {
  for (const fn of [play, next, queue, toast.error]) fn.mockClear();
});

describe("Blend items", () => {
  it("plays only items that are playable and have a track", () => {
    const missingFile = blendItem(1, { playable: false, availability: { code: "unavailable", label: "Can't be played right now" }, reference: { title: "Song t1", artist: "Artist t1", album: null, external_recording_id: null, reason: "file_missing", reason_label: "The file is missing" } });
    const items = [blendItem(0), missingFile, blendReference(2), blendItem(3)];
    expect(items.map(isPlayableItem)).toEqual([true, false, false, true]);
    expect(playableTracks(items).map((t) => t.id)).toEqual(["t0", "t3"]);
    expect(unplayableCount(items)).toBe(2);
    expect(unplayableReason(missingFile)).toBe("The file is missing");
    expect(unplayableReason(blendReference(2, { reference: null }))).toBe("Not in your library");
    expect(unplayableReason(items[0])).toBeNull();
  });

  it("plays in the Blend's context from a key, an index or the next playable item", () => {
    const items = [blendItem(0), blendReference(1), blendItem(2), blendItem(3)];
    const tracks = [items[0].track, items[2].track, items[3].track];
    expect(playItems(items, "t:t2", { blendId: "b1" })).toBe(true);
    expect(play).toHaveBeenLastCalledWith(tracks, 1, { context: { type: "blend", id: "b1" }, shuffle: undefined });
    playItems(items, 3, { blendId: "b1", shuffle: true });
    expect(play).toHaveBeenLastCalledWith(tracks, 2, { context: blendContext("b1"), shuffle: true });
    playItems(items, items[1].key, { blendId: "b1" }); // a reference starts at the next track
    expect(play).toHaveBeenLastCalledWith(tracks, 1, expect.anything());
    playItems(items, "t:unknown", { blendId: "b1" });
    expect(play).toHaveBeenLastCalledWith(tracks, 0, expect.anything());
  });

  it("says so instead of playing, queueing or playing next when nothing can be played", () => {
    const items = [blendReference(0), blendReference(1)];
    expect(playItems(items, undefined, { blendId: "b1" })).toBe(false);
    expect(queueItems(items)).toBe(false);
    expect(playItemsNext(items)).toBe(false);
    expect(play).not.toHaveBeenCalled();
    expect(queue).not.toHaveBeenCalled();
    expect(next).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledTimes(3);
    expect(queueItems([blendItem(0), blendReference(1)])).toBe(true);
    expect(queue).toHaveBeenCalledWith([blendItem(0).track], { kind: "blend" });
  });

  it("says what plays instead only when another recording does", () => {
    const swapped = blendItem(0, { key: "t:theirs", track: blendTrack("mine"), substitute: { kind: "same", label: "The same recording from another release" } });
    expect(substituteNote(swapped)).toBe("The same recording from another release");
    expect(substituteNote(blendItem(1))).toBeNull();
  });

  it("counts what is left out in words", () => {
    expect(hiddenText(0)).toBe("");
    expect(hiddenText(1)).toBe("1 track is hidden by your library restrictions.");
    expect(hiddenText(1200)).toBe("1,200 tracks are hidden by your library restrictions.");
    expect(skippedText(2)).toBe("2 tracks you can’t play are left out, as this Blend’s rules ask.");
    expect(leftOutText(0, 3)).toBe("");
    expect(leftOutText(1, 3)).toBe("1 track can’t be played by you: it stays in the list and is left out of playback, the queue and saved playlists.");
    expect(leftOutText(3, 3)).toBe("You can’t play any of these tracks.");
  });
});

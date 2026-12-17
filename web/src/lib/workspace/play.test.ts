import { beforeEach, describe, expect, it, vi } from "vitest";
import type { LibraryEntry } from "@/lib/api/types";
import { playEntry } from "./play";

const { tracks, playTracks, info } = vi.hoisted(() => ({ tracks: vi.fn(), playTracks: vi.fn(), info: vi.fn() }));
vi.mock("@/lib/blend/api", () => ({ blendsApi: { tracks } }));
vi.mock("@/lib/library/play", () => ({ playTracks }));
vi.mock("sonner", () => ({ toast: { info, error: vi.fn() } }));

const entry = { key: "blend:b1", kind: "blend", id: "b1", title: "Road trip" } as LibraryEntry;
const item = (id: string, playable = true) => ({ key: `t:${id}`, playable, track: playable ? { id } : null });

describe("playing a Blend from the sidebar (Phase 42)", () => {
  beforeEach(() => {
    for (const fn of [tracks, playTracks, info]) fn.mockReset();
  });

  it("plays what can be played, in the Blend's order, as the Blend", async () => {
    tracks.mockResolvedValue({ items: [item("1"), item("2", false), item("3")], hidden: 1, skipped: 0, warnings: [] });
    await playEntry(entry, true);
    expect(playTracks).toHaveBeenCalledWith([{ id: "1" }, { id: "3" }], 0, { context: { type: "blend", id: "b1" }, shuffle: true });
  });

  it("says so when nothing can", async () => {
    tracks.mockResolvedValue({ items: [item("2", false)], hidden: 0, skipped: 0, warnings: [] });
    await playEntry(entry);
    expect(playTracks).not.toHaveBeenCalled();
    expect(info).toHaveBeenCalledWith("“Road trip” has nothing to play.");
  });
});

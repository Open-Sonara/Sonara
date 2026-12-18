import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ApiTrack } from "@/lib/api/types";
import { withSource } from "@/lib/player/queue";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { addTracksToQueue, playNextTracks, playTracks } from "./play";
import { sourceHere } from "./play-source";

vi.mock("sonner", () => ({ toast: { info: vi.fn(), success: vi.fn(), error: vi.fn() } }));

const track = (id: string) => ({ id, title: id, artists: [], album: null, duration_ms: 1000, artwork_url: null, stream_url: `/api/v1/tracks/${id}/stream`, version_tags: [] }) as unknown as ApiTrack;

describe("what something is played from (Phase 43)", () => {
  it("is what its context says, else the page, else nothing", () => {
    expect(sourceHere({ type: "mix", id: "daily-1" }, "/library/tracks")).toEqual({ kind: "mix", ref: "daily-1" });
    expect(sourceHere({ type: "radio", id: `track:${"x".repeat(200)}` }, "/")?.ref).toHaveLength(96);
    expect(sourceHere({ type: "search", id: null }, "/")).toEqual({ kind: "search" });
    expect(sourceHere({ type: "album", id: "a1" }, "/artists/1")).toEqual({ kind: "artist_page" });
    expect(sourceHere(null, "/discover")).toEqual({ kind: "discover" });
    expect(sourceHere(null, "/discovery-of-something-else")).toBeNull();
    expect(sourceHere({ type: "album", id: "a1" }, "/admin/jobs")).toBeNull();
    expect(sourceHere(null, "/")).toBeNull();
  });

  it("can be put on entries", () => {
    expect(withSource([{ uid: "1" }, { uid: "2" }], "flow", "run-1")).toEqual([
      { uid: "1", source: { kind: "flow", ref: "run-1" } },
      { uid: "2", source: { kind: "flow", ref: "run-1" } },
    ]);
    expect(withSource([{ uid: "1" }], "insights")).toEqual([{ uid: "1", source: { kind: "insights" } }]);
  });

  describe("goes into the queue", () => {
    const sources = () => usePlayerStore.getState().queue.map((e) => [e.track.id, e.source ?? null]);
    beforeEach(() => {
      usePlayerStore.setState({ ...initialPlayerData });
      window.history.replaceState(null, "", "/artists/a1");
    });

    it("from where it's played, added or played next", () => {
      playTracks([track("a"), track("b")], 0, { context: { type: "artist", id: "a1" } });
      window.history.replaceState(null, "", "/search");
      addTracksToQueue([track("c")]);
      playNextTracks([track("d")], { kind: "related" });
      expect(sources()).toEqual([["a", { kind: "artist_page" }], ["d", { kind: "related" }], ["b", { kind: "artist_page" }], ["c", { kind: "search" }]]);
    });

    it("as the caller says, when it knows better", () => {
      playTracks([track("a")], 0, { context: { type: "artist", id: "a1" }, source: { kind: "watch" } });
      expect(sources()).toEqual([["a", { kind: "watch" }]]);
    });
  });
});

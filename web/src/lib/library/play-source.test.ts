import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ApiTrack } from "@/lib/api/types";
import { withSource } from "@/lib/player/queue";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { addTracksToQueue, playNextTracks, playTracks } from "./play";
import { relatedArtistHref, sourceHere } from "./play-source";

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

  it("names the list where Insights tells several apart", () => {
    const id = "0b8f2a52-6a1c-4c3e-9d0e-2f6f1f7a9b10";
    expect(sourceHere(null, "/mixes/mood-calm", "")).toEqual({ kind: "mix", ref: "mood-calm" });
    expect(sourceHere(null, `/playlists/${id}`, "")).toEqual({ kind: "playlist", ref: id });
    expect(sourceHere(null, "/smart-playlists/new", "")).toEqual({ kind: "playlist" });
    // an artist's page is a recommendation's when the related artists of another one led to it
    expect(sourceHere({ type: "artist", id: "a1" }, "/artists/a1", `?from=${id}`)).toEqual({ kind: "related", ref: `artist:${id}` });
    expect(sourceHere(null, "/artists/a1", "?from=somewhere")).toEqual({ kind: "artist_page" });
    expect(relatedArtistHref("a1", id)).toBe(`/artists/a1?from=${id}`);
    // Time Machine's suggestions have the name of their mode; what you played then isn't one
    expect(sourceHere({ type: "timemachine", id: "recommendations:range:2019-01-01..2019-03-31:then_and_now" }, "/time-machine")).toEqual({ kind: "time_machine", ref: "then_and_now" });
    expect(sourceHere({ type: "timemachine", id: "recommendations:year:2019:authentic" }, "/time-machine")).toEqual({ kind: "time_machine" });
    expect(sourceHere({ type: "module", id: "m1" }, "/")).toEqual({ kind: "module" });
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

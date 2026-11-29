import { describe, expect, it } from "vitest";
import { PLAYER_EXTRA_BLOCKS, SLOT_CONTEXT, slotContextParams, slotRefreshMs } from "./slots";

describe("slot context parameters", () => {
  it("send exactly the place's own context", () => {
    expect(slotContextParams({ slot: "album.header", context: "album_id" }, { album_id: "a1", track_id: "t1" })).toEqual({ album_id: "a1" });
    expect(slotContextParams({ slot: "home.top", context: null }, { album_id: "a1" })).toEqual({});
    expect(slotContextParams({ slot: "player.extra", context: "track_id" }, { track_id: "t9" })).toEqual({ track_id: "t9" });
  });

  it("ask nothing until the place has the id it needs", () => {
    expect(slotContextParams({ slot: "playlist.footer", context: "playlist_id" }, {})).toBeNull();
    expect(slotContextParams({ slot: "now_playing.top", context: "track_id" }, { track_id: null })).toBeNull();
  });

  it("fall back to the known context when the server leaves it out", () => {
    expect(slotContextParams({ slot: "artist.footer" }, { artist_id: "r1" })).toEqual({ artist_id: "r1" });
    expect(Object.keys(SLOT_CONTEXT)).toHaveLength(18);
  });

  it("refresh as the page or the item asks (at least 30 s)", () => {
    expect(slotRefreshMs(120, 3600)).toBe(120_000);
    expect(slotRefreshMs(null, 3600)).toBe(3_600_000);
    expect(slotRefreshMs(undefined, 10)).toBe(false);
    expect(slotRefreshMs(null, null)).toBe(false);
  });

  it("keep the player bar's space for badges, links and buttons", () => {
    expect(PLAYER_EXTRA_BLOCKS).toEqual(["badge", "link", "button"]);
  });
});

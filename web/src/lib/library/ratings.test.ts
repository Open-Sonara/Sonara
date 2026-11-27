import { describe, expect, it } from "vitest";
import { isRating, nextRating, ratingLabel, withTrackRating } from "./ratings";

const track = (id: string, rating: number | null = null) => ({ id, title: id, stream_url: `/s/${id}`, rating });

describe("ratings", () => {
  it("labels and toggles", () => {
    expect(ratingLabel(null)).toBe("Not rated");
    expect(ratingLabel(1)).toBe("1 star");
    expect(ratingLabel(4)).toBe("4 stars");
    expect(nextRating(3, 3)).toBeNull();
    expect(nextRating(3, 5)).toBe(5);
    expect(isRating(0)).toBe(false);
    expect(isRating(5)).toBe(true);
  });

  it("patches the rating on every copy of a track and keeps other branches identical", () => {
    const other = { items: [track("b")] };
    const data = { pages: [{ items: [track("a"), track("c")], next_cursor: null }], extra: other, album: { id: "x", tracks: [track("a", 2)] } };
    const next = withTrackRating(data, "a", 4);
    expect(next.pages[0].items[0].rating).toBe(4);
    expect(next.album.tracks[0].rating).toBe(4);
    expect(next.pages[0].items[1]).toBe(data.pages[0].items[1]);
    expect(next.extra).toBe(other);
    expect(withTrackRating(data, "zzz", 4)).toBe(data);
    // A non-track object with the same id (an album) is left alone.
    expect(withTrackRating({ id: "a", title: "Album" }, "a", 5)).toEqual({ id: "a", title: "Album" });
  });
});

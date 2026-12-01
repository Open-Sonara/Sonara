import { describe, expect, it } from "vitest";
import type { Album, ApiTrack, Artist } from "@/lib/api/types";
import { topResultOf } from "./top-result";

const track = { id: "t1", title: "Broken" } as ApiTrack;
const album = { id: "al1", title: "Broken" } as Album;
const artist = { id: "ar1", name: "Broken Iris" } as Artist;
const lists = { tracks: [track], albums: [album], artists: [artist] };

describe("topResultOf", () => {
  it("finds the top result in its list", () => {
    expect(topResultOf({ ...lists, top: { kind: "track", id: "t1" } })).toEqual({ kind: "track", track });
    expect(topResultOf({ ...lists, top: { kind: "album", id: "al1" } })).toEqual({ kind: "album", album });
    expect(topResultOf({ ...lists, top: { kind: "artist", id: "ar1" } })).toEqual({ kind: "artist", artist });
  });

  it("is null without a top result, or when it isn't in the lists (an older server)", () => {
    expect(topResultOf(lists)).toBeNull();
    expect(topResultOf({ ...lists, top: null })).toBeNull();
    expect(topResultOf({ ...lists, top: { kind: "track", id: "missing" } })).toBeNull();
  });
});

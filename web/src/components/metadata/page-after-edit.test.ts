import { describe, expect, it } from "vitest";
import type { TrackMetadata } from "@/lib/api/types";
import { pageAfterEdit } from "./track-editor-dialog";

const t = (album: string | null, artists: string[]) =>
  ({ id: "t1", album: album ? { id: album, title: album } : null, artists: artists.map((id) => ({ id, name: id })) }) as unknown as TrackMetadata["track"];

describe("pageAfterEdit", () => {
  it("goes to the track when the album or artist page it was on lost it", () => {
    expect(pageAfterEdit("/albums/old", t("old", ["fufu"]), t("new", ["fufu"]))).toBe("/tracks/t1");
    expect(pageAfterEdit("/artists/fufu", t("old", ["fufu"]), t("old", ["wtd"]))).toBe("/tracks/t1");
  });
  it("stays everywhere else", () => {
    expect(pageAfterEdit("/albums/old", t("old", ["fufu"]), t("old", ["wtd"]))).toBeNull();
    expect(pageAfterEdit("/artists/fufu", t("old", ["fufu"]), t("old", ["fufu", "wtd"]))).toBeNull();
    expect(pageAfterEdit("/playlists/p", t("old", ["fufu"]), t("new", ["wtd"]))).toBeNull();
    expect(pageAfterEdit("/tracks/t1", t("old", ["fufu"]), t("new", ["wtd"]))).toBeNull();
  });
});

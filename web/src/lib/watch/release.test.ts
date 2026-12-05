import { beforeEach, describe, expect, it, vi } from "vitest";
import { watchKeys } from "./api";
import {
  changeText,
  completionText,
  confidenceText,
  dateChangeText,
  isUpcoming,
  lifecycleTone,
  precisionText,
  providerName,
  regionName,
  regionText,
  releaseDateText,
  releaseKeys,
  releaseTypeText,
  releaseWhenText,
  watchReleaseApi,
} from "./release";
import type { ChangeEventView } from "./types";

const calls: string[] = [];
vi.mock("@/lib/api/client", () => ({
  api: {
    get: (path: string) => {
      calls.push(path);
      return Promise.resolve({ items: [], next_cursor: null });
    },
  },
}));

beforeEach(() => {
  calls.length = 0;
});

const ID = "0193a2b4-0000-7000-8000-000000000001";

function change(over: Partial<ChangeEventView>): ChangeEventView {
  return {
    id: "c1",
    change_type: "update",
    subject_kind: "release_group",
    field: null,
    old_value: null,
    new_value: null,
    title: null,
    provider: null,
    confidence: null,
    is_new_release: false,
    observed_at: "2027-03-01T10:00:00Z",
    artist_id: null,
    musicbrainz_artist_id: null,
    release_group_id: ID,
    edition_id: null,
    track_id: null,
    external_recording_id: null,
    music_video_id: null,
    ...over,
  };
}

describe("release client", () => {
  it("keeps its keys under the Watch release keys, so release changes invalidate them", () => {
    expect(releaseKeys.list({ upcoming: true }).slice(0, 2)).toEqual([...watchKeys.releases]);
    expect(releaseKeys.detail(ID)).toEqual(watchKeys.release(ID));
    expect(releaseKeys.history(ID).slice(0, 4)).toEqual([...watchKeys.release(ID)]);
    expect(releaseKeys.availability(ID).slice(0, 4)).toEqual([...watchKeys.release(ID)]);
    expect(releaseKeys.forAlbum(ID).slice(0, 2)).toEqual([...watchKeys.releases]);
  });

  it("calls the release routes, repeating list filters", async () => {
    await watchReleaseApi.list({ lifecycle: ["delayed", "cancelled"], monitored: true, sort: "date", cursor: undefined });
    await watchReleaseApi.forAlbum(ID);
    await watchReleaseApi.detail(ID);
    await watchReleaseApi.history(ID);
    await watchReleaseApi.availability(ID);
    expect(calls).toEqual([
      "/watch/releases?lifecycle=delayed&lifecycle=cancelled&monitored=true&sort=date",
      `/watch/releases?album_id=${ID}&limit=5`,
      `/watch/releases/${ID}`,
      `/watch/releases/${ID}/history?limit=50`,
      `/watch/releases/${ID}/availability`,
    ]);
  });
});

describe("release words", () => {
  it("say a date at its own precision, never a day nobody gave", () => {
    expect(releaseDateText("2027-05-22")).toBe("22 May 2027");
    expect(releaseDateText("2027-05")).toBe("May 2027");
    expect(releaseDateText("2027")).toBe("2027");
    expect(precisionText("month")).toBe("Month only");
    expect(precisionText("year")).toBe("Year only");
  });

  it("say when a release comes out from its lifecycle", () => {
    expect(releaseWhenText({ date: "2027-05", lifecycle: "announced" })).toBe("Expected May 2027");
    expect(releaseWhenText({ date: "2027-05-22", lifecycle: "delayed" })).toBe("Expected 22 May 2027");
    expect(releaseWhenText({ date: "2027-05-22", lifecycle: "released" })).toBe("Released 22 May 2027");
    expect(releaseWhenText({ date: "2027-05-22", lifecycle: "cancelled" })).toBe("Cancelled");
    expect(releaseWhenText({ date: null, lifecycle: "unconfirmed" })).toBe("Date not announced yet");
    expect(isUpcoming("pre_release")).toBe(true);
    expect(isUpcoming("available")).toBe(false);
  });

  it("tone lifecycles and name confidences", () => {
    expect(lifecycleTone("available")).toBe("good");
    expect(lifecycleTone("delayed")).toBe("warning");
    expect(lifecycleTone("withdrawn")).toBe("bad");
    expect(lifecycleTone("announced")).toBe("neutral");
    expect(confidenceText("conflicting")).toBe("Sources disagree");
    expect(confidenceText(null)).toBeNull();
  });

  it("describe date history and catalog changes without URLs", () => {
    expect(dateChangeText({ observed_at: "", provider: "musicbrainz", edition_id: null, old_value: "2027-05", new_value: "2027-05-22", old_precision: "month", new_precision: "day", confidence: "catalog" })).toBe(
      "May 2027 → 22 May 2027 (MusicBrainz)",
    );
    expect(changeText(change({ change_type: "lifecycle", field: "lifecycle", old_value: "scheduled", new_value: "delayed" }))).toBe("Now delayed, was scheduled");
    expect(changeText(change({ change_type: "addition", is_new_release: true, provider: "deezer" }))).toBe("Newly listed (Deezer)");
    expect(changeText(change({ change_type: "addition", is_new_release: false }))).toBe("Older release found");
    expect(changeText(change({ change_type: "update", field: "date", old_value: "2027-05", new_value: "2027-06-02" }))).toBe("Changed date: May 2027 → 2 June 2027");
    expect(changeText(change({ change_type: "update", field: "label", old_value: "Warp", new_value: "Ninja Tune" }))).toBe("Changed label: Warp → Ninja Tune");
    expect(changeText(change({ change_type: "removal", field: "listing", provider: "deezer" }))).toBe("No longer listed (Deezer)");
    expect(changeText(change({ change_type: "addition", subject_kind: "edition", field: "tracklist" }))).toBe("Tracklist listed");
    expect(providerName("some_shop")).toBe("Some shop");
  });

  it("count a partial release and name regions", () => {
    expect(completionText({ owned: 0, released: 1, total: 3, partial: true, edition_id: ID })).toBe("1 of 3 tracks out · 0 owned");
    expect(completionText({ owned: 9, released: 12, total: 12, partial: false, edition_id: ID })).toBe("12 tracks · 9 owned");
    expect(regionName("XW")).toBe("Worldwide");
    expect(regionName("XE")).toBe("Europe");
    expect(regionName("JP")).toBe("Japan");
    expect(regionText({ region: "GB", state: "available", available_from: "2027-05-22", providers: ["musicbrainz"], edition_ids: [], preferred: true })).toBe("Available since 22 May 2027");
    expect(regionText({ region: "JP", state: "scheduled", available_from: null, providers: ["musicbrainz"], edition_ids: [], preferred: false })).toBe("Date not known");
    expect(releaseTypeText({ primary_type: "ep", secondary_types: ["remix"] })).toBe("EP · remix");
    expect(releaseTypeText({ primary_type: null, secondary_types: [] })).toBe("Release");
  });
});

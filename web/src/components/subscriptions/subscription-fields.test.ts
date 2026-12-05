import { describe, expect, it } from "vitest";
import type { Subscription } from "@/lib/api/types";
import { profileNote } from "./new-subscription-dialog";
import { acquisitionChoices, formStateFrom, initialFormState, settingsBody } from "./subscription-fields";

const sub = (over: Partial<Subscription> = {}): Subscription => ({
  id: "s1",
  name: "Mix",
  provider: "youtube",
  source_kind: "playlist",
  source_id: "PL1",
  source_url: "https://www.youtube.com/playlist?list=PL1",
  mode: "sync",
  acquisition_mode: "none",
  schedule: "daily",
  cron: null,
  enabled: true,
  playlist_id: null,
  min_duration_s: null,
  max_duration_s: null,
  max_entries: 500,
  removal_policy: "unlink",
  last_sync_at: null,
  last_success_at: null,
  last_error: null,
  next_sync_at: null,
  counts: {},
  created_at: "2026-12-01T00:00:00Z",
  ...over,
});

describe("the subscription settings body", () => {
  it("leaves the missing-tracks mode out when editing didn't change it (Watch's choice and its origin stay)", () => {
    const watchChose = sub({ acquisition_mode: "automatic" });
    const body = settingsBody({ ...formStateFrom(watchChose), schedule: "weekly" }, true, watchChose.acquisition_mode);
    expect(body).not.toHaveProperty("acquisition_mode");
    expect(body.schedule).toBe("weekly");
    expect(settingsBody({ ...formStateFrom(watchChose), acquisition_mode: "manual_approval" }, true, "automatic").acquisition_mode).toBe("manual_approval");
  });

  it("never turns the wishlist into “don’t download” for someone without the acquisition permission", () => {
    const wished = sub({ acquisition_mode: "wishlist" });
    expect(settingsBody({ ...formStateFrom(wished), name: "Renamed" }, false, "wishlist")).not.toHaveProperty("acquisition_mode");
    expect(settingsBody({ ...formStateFrom(wished), acquisition_mode: "none" }, false, "wishlist").acquisition_mode).toBe("none");
    // A downloading mode set before the permission went away is kept as it is (not sent), never sent anew.
    expect(settingsBody(formStateFrom(sub({ acquisition_mode: "automatic" })), false, "automatic")).not.toHaveProperty("acquisition_mode");
    expect(settingsBody({ ...initialFormState(false), acquisition_mode: "automatic" }, false).acquisition_mode).toBe("none");
  });

  it("sends “none” for metadata only, and every mode on create", () => {
    expect(settingsBody({ ...formStateFrom(sub({ acquisition_mode: "wishlist" })), mode: "metadata_only" }, true, "wishlist").acquisition_mode).toBe("none");
    expect(settingsBody({ ...initialFormState(true), acquisition_mode: "wishlist" }, true).acquisition_mode).toBe("wishlist");
    expect(settingsBody(initialFormState(false), false).acquisition_mode).toBe("none");
  });

  it("offers the wishlist to everyone and downloading only with the permission", () => {
    expect(acquisitionChoices(true, "none")).toEqual(["none", "manual_approval", "automatic", "wishlist"]);
    expect(acquisitionChoices(false, "none")).toEqual(["none", "wishlist"]);
    expect(acquisitionChoices(false, "automatic")).toEqual(["none", "automatic", "wishlist"]);
  });

  it("says what the monitoring profile turns on for a new subscription", () => {
    expect(profileNote("wishlist", ["notify"])).toBe(
      "From your monitoring profile (Watch): missing tracks: add to my wishlist; notifications when the playlist changes. Within your limit of watched playlists; you can change it on the playlist in Watch afterwards.",
    );
    expect(profileNote(null, ["discovery_playlist"])).toContain("(Watch): a playlist of its new finds.");
  });
});

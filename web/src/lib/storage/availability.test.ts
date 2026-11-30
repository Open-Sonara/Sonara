import { describe, expect, it } from "vitest";
import { availabilityMark, copyActions, restoreStatus, skipToast } from "./availability";
import type { CopyOut } from "./types";

const copy = (over: Partial<CopyOut> = {}): CopyOut => ({
  id: "c1",
  location: { id: "l1", name: "B2", tier: "warm", kind: "s3" },
  key: "Artist/Album/01.flac",
  role: "replica",
  state: "present",
  size_bytes: 1000,
  verified_at: null,
  verify_ok: null,
  preferred: false,
  archived: false,
  restore: null,
  ...over,
});

describe("availability in track rows", () => {
  it("marks unavailable and archived tracks, and nothing else", () => {
    expect(availabilityMark("unavailable")).toMatchObject({ dim: true, label: "unavailable right now", tooltip: "Stored on a location that’s unavailable right now" });
    expect(availabilityMark("archived")).toMatchObject({ dim: true, tooltip: "Archived: restore it to play" });
    expect(availabilityMark("cached")).toBeNull();
    expect(availabilityMark("available")).toBeNull();
    expect(availabilityMark("missing")).toBeNull();
    expect(availabilityMark(undefined)).toBeNull();
  });

  it("says what the player did", () => {
    expect(skipToast("Song", "unavailable", true)).toEqual({ message: "“Song” is unavailable right now", description: "It’s stored on a location that can’t be reached. Skipped to the next track." });
    expect(skipToast("Song", "archived", false).description).toBe("Restore it to play it. Playback stopped.");
  });
});

describe("what the track storage panel offers for a copy", () => {
  it("never removes or prefers the primary copy", () => {
    expect(copyActions(copy({ id: null, role: "primary" }))).toEqual({ prefer: null, remove: false, restore: false });
  });

  it("prefers present copies for streaming, or stops preferring them; backups are never preferred", () => {
    expect(copyActions(copy())).toEqual({ prefer: "prefer", remove: true, restore: false });
    expect(copyActions(copy({ preferred: true })).prefer).toBe("unprefer");
    expect(copyActions(copy({ role: "backup" })).prefer).toBeNull();
    expect(copyActions(copy({ state: "missing" })).prefer).toBeNull();
    expect(copyActions(copy({ state: "copying" })).remove).toBe(false);
  });

  it("restores archived copies (the primary too) unless a restore is under way", () => {
    expect(copyActions(copy({ archived: true, state: "archived" }))).toEqual({ prefer: null, remove: true, restore: true });
    expect(copyActions(copy({ id: null, role: "primary", archived: true })).restore).toBe(true);
    expect(copyActions(copy({ archived: true, restore: { in_progress: true, expires_at: null } })).restore).toBe(false);
    expect(copyActions(copy({ archived: true, state: "restoring" })).restore).toBe(false);
  });

  it("shows restore status only when the provider reports it", () => {
    const date = (iso: string) => iso.slice(0, 10);
    expect(restoreStatus(copy(), date)).toBeNull();
    expect(restoreStatus(copy({ restore: { in_progress: true, expires_at: null } }), date)).toMatch(/^Restoring/);
    expect(restoreStatus(copy({ restore: { in_progress: false, expires_at: "2026-12-07T00:00:00Z" } }), date)).toBe("Restored until 2026-12-07");
  });
});

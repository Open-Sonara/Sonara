import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { blendItem } from "./fixtures";
import { addedRows, changesText, cooldownUntil, familiarityText, isVersionConflict, moveKey, nudgeKey, retryAt, rulesSummary, shareCandidates, sizeText, type Curated, type BlendMemberRow } from "./playlist";

const curatedItem = (n: number, over: Partial<Curated["added"][number]> = {}) => ({ ...blendItem(n, { section: "curated" }), note: null, by: { member_id: null, name: "A participant", color: null, you: false }, suggested: false, hide_name: null, in_playlist: true, ...over });

describe("the playlist's added tracks", () => {
  it("shows each added track as the playlist does, with who added it, and the ones kept out", () => {
    const playlist = [blendItem(1, { section: "curated", substitute: { kind: "same", label: "Plays from another release" } }), blendItem(2)];
    const curated: Curated = { version: 4, added: [curatedItem(1, { note: "For the drive" }), curatedItem(3, { in_playlist: false })], pinned: [], hidden: 0, can_curate: true };
    const rows = addedRows(curated, playlist);
    expect(rows.map((r) => r.key)).toEqual(["t:t1", "t:t3"]);
    expect(rows[0].substitute?.label).toBe("Plays from another release");
    expect(rows[0].note).toBe("For the drive");
    expect(rows[1].in_playlist).toBe(false);
    expect(addedRows(undefined, playlist).map((r) => r.key)).toEqual(["t:t1"]);
  });

  it("moves a key, and says when nothing changes", () => {
    const order = ["a", "b", "c", "d"];
    expect(moveKey(order, "a", 2)).toEqual(["b", "c", "a", "d"]);
    expect(moveKey(order, "d", 0)).toEqual(["d", "a", "b", "c"]);
    expect(moveKey(order, "b", 1)).toBeNull();
    expect(moveKey(order, "x", 1)).toBeNull();
    expect(nudgeKey(order, "c", -1)).toEqual(["a", "c", "b", "d"]);
    expect(nudgeKey(order, "a", -1)).toBeNull();
    expect(nudgeKey(order, "d", 1)).toBeNull();
  });

  it("knows a version conflict and the server's cooldown", () => {
    expect(isVersionConflict(new ApiError({ status: 409, code: "conflict", message: "Changed." }))).toBe(true);
    expect(isVersionConflict(new ApiError({ status: 409, code: "blend_refresh_too_soon", message: "Soon." }))).toBe(false);
    expect(retryAt(new ApiError({ status: 409, code: "blend_refresh_too_soon", message: "Soon.", details: { retry_at: "2026-12-17T12:00:00Z" } }))).toBe("2026-12-17T12:00:00Z");
    expect(retryAt(new Error("x"))).toBeNull();
    const now = new Date("2026-12-17T11:50:00Z");
    expect(cooldownUntil("2026-12-17T11:45:00Z", 15, false, now)?.toISOString()).toBe("2026-12-17T12:00:00.000Z");
    expect(cooldownUntil("2026-12-17T11:45:00Z", 15, true, now)).toBeNull();
    expect(cooldownUntil("2026-12-17T11:00:00Z", 15, false, now)).toBeNull();
    expect(cooldownUntil(null, 15, false, now)).toBeNull();
  });

  it("says sizes, changes and rules in words", () => {
    expect(sizeText({ tracks: 1, duration_ms: null })).toBe("1 track");
    expect(changesText({ new: 12, left: 9 })).toBe("12 tracks came in and 9 tracks left since the last playlist.");
    expect(changesText({ new: 0, left: 0 })).toBe("Nothing changed since the last playlist.");
    expect(changesText({ new: null, left: null })).toBeNull();
    expect(familiarityText(70)).toBe("Mostly music people know");
    const words = rulesSummary({ length: { unit: "minutes", value: 90 }, artist_max: 2, versions: { one_per_work: true, choice: "collective", exclude: [] }, order: "smooth" }, (list, id) => (list === "orders" && id === "smooth" ? "Smooth" : null));
    expect(words).toEqual(["About 90 minutes long", "At most 2 tracks by one artist", "One version of each song", "Order: Smooth"]);
  });

  it("offers only named people with an account to share with", () => {
    const row = (over: Partial<BlendMemberRow>): BlendMemberRow => ({ member_id: "m", name: "Ana", color: 1, you: false, anonymous: false, kind: "user", role: "participant", away: false, ...over });
    const people = [row({ name: "Ana" }), row({ name: "You", you: true }), row({ name: "Participant", anonymous: true }), row({ name: "Gwen", kind: "guest" }), row({ name: "Away", away: true })];
    expect(shareCandidates(people).map((p) => p.name)).toEqual(["Ana"]);
  });
});

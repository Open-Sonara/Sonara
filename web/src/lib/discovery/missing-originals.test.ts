import { describe, expect, it } from "vitest";
import type { MissingOriginal } from "@/lib/api/types";
import { bulkActions, bulkResultText, identityText, recordingRefText, relationshipText, rowActions } from "./missing-originals";

const row = (over: Partial<MissingOriginal> = {}): MissingOriginal =>
  ({
    status: "candidate",
    candidate: { id: "c1" },
    wishlist: null,
    confirmed: false,
    version_types: ["nightcore"],
    relationship: "derived_from",
    ...over,
  }) as unknown as MissingOriginal;

const everyone = { canStream: true, canAcquire: false, canReview: false };
const admin = { canStream: true, canAcquire: true, canReview: true };

describe("missing originals", () => {
  it("offers each person only what they may do", () => {
    expect(bulkActions(everyone)).toEqual(["wishlist", "find_source", "search", "dismiss"]);
    expect(bulkActions(admin)).toEqual(["wishlist", "find_source", "acquire", "confirm", "reject", "ignore", "search", "dismiss"]);
    expect(rowActions(row(), everyone)).toEqual(["wishlist", "find_source", "search", "dismiss"]);
    expect(rowActions(row(), admin)).toEqual(["wishlist", "acquire", "find_source", "search", "confirm", "reject", "dismiss", "ignore", "always"]);
  });

  it("needs a candidate for most actions and follows the row's state", () => {
    expect(rowActions(row({ candidate: null, status: "missing" }), admin)).toEqual(["search", "ignore", "always"]);
    expect(rowActions(row({ status: "ignored" }), admin)).toEqual(["unignore"]);
    expect(rowActions(row({ confirmed: true }), admin)).not.toContain("confirm");
    const queued = row({ wishlist: { status: "queued" } as MissingOriginal["wishlist"] });
    expect(rowActions(queued, admin)).not.toContain("acquire");
    expect(rowActions(queued, admin)).not.toContain("wishlist");
  });

  it("says where the identity comes from and how recordings relate", () => {
    expect(identityText("none")).toMatch(/isn’t established/);
    expect(identityText(null)).toBe("");
    expect(relationshipText({ relationship: "derived_from" })).toBe("Made from the original");
    expect(relationshipText({ relationship: "recording_of" })).toBe("Another performance of the song");
    expect(recordingRefText("Earliest known", { recording_id: "r", title: "Song", artists: ["Artist"], release_year: 1984, provider: "deezer", external_id: "1", why: null })).toBe("Earliest known: Song by Artist (1984)");
    expect(recordingRefText("Best known", null)).toBeNull();
  });

  it("sums up bulk results", () => {
    expect(bulkResultText("wishlist", [{ ok: true, message: null }, { ok: true, message: null }])).toBe("2 added to your wishlist.");
    expect(bulkResultText("confirm", [{ ok: true, message: null }, { ok: false, message: "There is no candidate to confirm." }])).toBe("1 confirmed; 1 couldn’t be (There is no candidate to confirm.).");
  });
});

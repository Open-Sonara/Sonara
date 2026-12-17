import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { askedChanges, completeChoices, contributes, hoursText, INVITATION_INVALID, invitationDurations, joinProblem, linkAddress, notGiven, startingSharing, today, usesText } from "./people";

const IDS = ["artists", "tracks", "genres", "statistics", "modules"];
const sw = (id: string, requested: boolean) => ({ id, label: id[0].toUpperCase() + id.slice(1), description: "", requested, suggested: false });

describe("choices", () => {
  it("says every switch, off unless it was turned on", () => {
    expect(completeChoices(IDS, { sharing: { artists: true, tracks: false, unknown: true } })).toEqual({
      sharing: { artists: true, tracks: false, genres: false, statistics: false, modules: false },
      anonymous: false,
      history_from: null,
    });
    expect(completeChoices(IDS, { sharing: {}, anonymous: true, history_from: "2026-12-17" })).toMatchObject({ anonymous: true, history_from: "2026-12-17" });
  });

  it("starts with what the Blend asks for and one's own defaults allow, nothing else", () => {
    const requested = { artists: true, tracks: true, genres: false, statistics: true, modules: true };
    const own = { artists: true, tracks: false, genres: true, statistics: true, modules: false };
    expect(startingSharing(IDS, requested, own)).toEqual({ artists: true, tracks: false, genres: false, statistics: true, modules: false });
  });

  it("knows when nothing about one's music is used", () => {
    expect(contributes({ statistics: true, history: true })).toBe(false);
    expect(contributes({ genres: true })).toBe(true);
  });

  it("lists what the Blend asks for and isn't given, and what it asks for more or less than before", () => {
    const switches = [sw("artists", true), sw("tracks", true), sw("modules", false)];
    expect(notGiven(switches, { artists: true, tracks: false, modules: false }).map((s) => s.id)).toEqual(["tracks"]);
    const before = [sw("artists", true), sw("tracks", false), sw("modules", true)];
    const after = [sw("artists", true), sw("tracks", true), sw("modules", false)];
    expect(askedChanges(before, after)).toEqual({ more: ["Tracks"], less: ["Modules"] });
  });

  it("gives today as a day of this browser", () => {
    expect(today(new Date(2026, 0, 5, 23, 30))).toBe("2026-01-05");
  });
});

describe("invitations", () => {
  it("says durations in hours or days", () => {
    expect(hoursText(1)).toBe("1 hour");
    expect(hoursText(30)).toBe("30 hours");
    expect(hoursText(24)).toBe("1 day");
    expect(hoursText(336)).toBe("14 days");
  });

  it("offers the usual durations up to the server's limit, with the limit and the default", () => {
    expect(invitationDurations(48, 24)).toEqual([1, 6, 24, 48]);
    expect(invitationDurations(100, 168)).toEqual([1, 6, 24, 72, 100]);
    expect(invitationDurations(8760, 168)).toContain(8760);
  });

  it("makes a link's whole address and says how often it was used", () => {
    expect(linkAddress("/blends/join/abc", "https://music.example")).toBe("https://music.example/blends/join/abc");
    expect(usesText(null, null)).toBeNull();
    expect(usesText(1, 5)).toBe("Used 1 of 5 times");
    expect(usesText(2, null)).toBe("Used 2 times; no limit");
  });

  it("has one answer for every invitation that doesn't work, and words for the other refusals", () => {
    expect(joinProblem(new ApiError({ status: 404, code: "blend_invitation_invalid", message: "x" }))).toBe(INVITATION_INVALID);
    expect(joinProblem(new ApiError({ status: 409, code: "blend_full", message: "This Blend is full (12 people)." }))).toBe("This Blend is full (12 people).");
    expect(joinProblem(new ApiError({ status: 403, code: "demo_restricted", message: "x" }))).toMatch(/Demo accounts/);
    expect(joinProblem(new ApiError({ status: 500, code: "internal_error", message: "x" }))).toBeNull();
    expect(joinProblem(new Error("x"))).toBeNull();
  });
});

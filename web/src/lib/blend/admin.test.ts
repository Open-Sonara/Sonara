import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { outdatedText, refreshProblem, turnoverText, waitingText } from "./actions";
import { binText, type BlendServerSettings, serverSettingsProblems } from "./admin";

const SERVER: BlendServerSettings = {
  enabled: true,
  max_participants: 12,
  max_tracks: 200,
  max_blends_per_person: 20,
  min_interval_hours: 6,
  manual_cooldown_minutes: 10,
  max_concurrent_jobs: 2,
  refreshes_per_tick: 20,
  snapshots_kept: 30,
  allow_links: true,
  invitation_max_days: 14,
  guests_enabled: false,
  guests_per_blend: 5,
  guest_max_days: 7,
  external_discovery: true,
  advanced_analysis: true,
  digest_frequency: "off",
};

describe("the server's settings", () => {
  it("checks each number's range", () => {
    expect(serverSettingsProblems(SERVER)).toEqual({});
    expect(serverSettingsProblems({ ...SERVER, max_participants: 1, max_concurrent_jobs: 5, snapshots_kept: Number.NaN, manual_cooldown_minutes: 0 })).toEqual({
      max_participants: "Enter a whole number from 2 to 50.",
      max_concurrent_jobs: "Enter a whole number from 1 to 4.",
      snapshots_kept: "Enter a whole number from 5 to 365.",
    });
  });

  it("says how long the recycle bin keeps a Blend when it's known", () => {
    expect(binText(30)).toBe("It goes to the recycle bin for 30 days, and can be restored from there.");
    expect(binText(1)).toContain("for 1 day,");
    expect(binText(null)).toBe("It goes to the recycle bin, and can be restored from there.");
  });
});

describe("the Overview's words", () => {
  it("says when the next refresh can be asked for", () => {
    const soon = new ApiError({ status: 409, code: "blend_refresh_too_soon", message: "x", details: { retry_at: "2026-12-17T12:00:00Z" } });
    expect(refreshProblem(soon, () => "noon")).toBe("A new playlist was made a moment ago. You can ask for the next one from noon.");
    expect(refreshProblem(new ApiError({ status: 409, code: "blend_refresh_too_soon", message: "x" }), () => "")).toMatch(/Try again a little later/);
    expect(refreshProblem(new ApiError({ status: 409, code: "conflict", message: "x" }), () => "")).toBeNull();
  });

  it("says what a Blend without a playlist waits for", () => {
    const base = { has_playlist: false, job: null, last_error: null, participants: 1, status: "active" as const };
    expect(waitingText(base)).toBe("The playlist is made when the first person joins.");
    expect(waitingText({ ...base, participants: 3 })).toMatch(/next refresh/);
    expect(waitingText({ ...base, status: "archived" })).toBe("This Blend has no playlist.");
    expect(waitingText({ ...base, has_playlist: true })).toBeNull();
  });

  it("says what changed since the last playlist, and how much it changed", () => {
    const triggers = [
      { id: "join", label: "Someone joined" },
      { id: "rules", label: "Settings changed" },
    ];
    expect(outdatedText([], triggers)).toBeNull();
    expect(outdatedText(["join", "rules", "join"], triggers)).toBe("Changed since the last playlist: someone joined, settings changed.");
    expect(outdatedText(["unknown"], triggers)).toBe("Something changed since the last playlist.");
    expect(turnoverText({ new: 12, left: 1 })).toBe("The last playlist brought 12 new tracks; 1 left.");
    expect(turnoverText({ new: null, left: 1 })).toBeNull();
  });
});

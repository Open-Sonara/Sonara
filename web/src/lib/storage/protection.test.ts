import { describe, expect, it } from "vitest";
import {
  describeActions,
  draftFrom,
  draftToBody,
  emptyDraft,
  joinBytes,
  linkLifetimeWarning,
  moveAction,
  splitBytes,
  subjectLabel,
  usedShare,
  validateDraft,
  type Allowance,
} from "./protection";

const GB = 1024 ** 3;

describe("byte amounts", () => {
  it("edits round amounts in the largest unit and converts back", () => {
    expect(splitBytes(50 * GB)).toEqual({ amount: 50, unit: "GB" });
    expect(splitBytes(2 * 1024 * GB)).toEqual({ amount: 2, unit: "TB" });
    expect(splitBytes(1.5 * GB)).toEqual({ amount: 1.5, unit: "GB" });
    expect(splitBytes(300 * 1024 ** 2)).toEqual({ amount: 300, unit: "MB" });
    expect(splitBytes(null)).toEqual({ amount: null, unit: "GB" });
    expect(joinBytes(1.5, "GB")).toBe(1.5 * GB);
    expect(joinBytes(null, "GB")).toBeNull();
    expect(joinBytes(0, "MB")).toBeNull();
    expect(joinBytes(Number.NaN, "MB")).toBeNull();
  });
});

describe("the allowance form", () => {
  it("needs a name, a target for scopes that have one, and at least one limit", () => {
    const draft = { ...emptyDraft(), scope: "user" as const };
    expect(validateDraft(draft)).toEqual({ name: "Give the allowance a name.", scopeId: "Choose what this allowance covers.", limits: "Set at least one limit." });
    expect(validateDraft({ ...draft, name: "Alex", scopeId: "u1", maxStreams: 2 })).toEqual({});
  });

  it("checks the emergency allowance and the warning level", () => {
    const base = { ...emptyDraft(), name: "Family", maxStreams: 3 };
    expect(validateDraft({ ...base, actions: ["emergency"] }).emergency).toBe("The emergency action needs a transfer limit and an emergency allowance.");
    expect(validateDraft({ ...base, emergencyAmount: 1 }).emergency).toBe("An emergency allowance needs a transfer limit.");
    expect(validateDraft({ ...base, transferAmount: 10, emergencyAmount: 1, actions: ["emergency"] })).toEqual({});
    expect(validateDraft({ ...base, lowPercent: 120 }).lowPercent).toBe("Between 0 and 99 %.");
    expect(validateDraft({ ...base, maxRateKbps: 32 }).maxRateKbps).toBe("At least 64 kbps.");
  });

  it("builds the request body: targets, media types and per-person counting only where they apply", () => {
    const body = draftToBody({ ...emptyDraft(), name: " Videos ", scope: "media_type", mediaType: "video", scopeId: "ignored", transferAmount: 20, countLocal: true, perUser: false });
    expect(body).toMatchObject({ name: "Videos", scope: "media_type", scope_id: null, media_type: "video", per_user: false, deliveries: "all", transfer_bytes: 20 * GB, actions: ["prefer_local", "disable_prefetch"] });
    expect(draftToBody({ ...emptyDraft(), scope: "user", scopeId: "u1", perUser: true }).per_user).toBe(false);
    expect(draftToBody({ ...emptyDraft(), maxStreams: Number.NaN, requestsPerMinute: 2.4 })).toMatchObject({ max_streams: null, requests_per_minute: 2 });
  });

  it("round-trips a saved allowance", () => {
    const saved: Allowance = {
      ...draftToBody({ ...emptyDraft(), name: "Guests", scope: "role", scopeId: "r1", transferAmount: 5, period: "week", actions: ["prefer_local", "require_approval"] }),
      id: "a1",
      scope_label: "Role: Guests",
      created_at: "2026-12-01T00:00:00Z",
      updated_at: "2026-12-01T00:00:00Z",
      usage: [],
      approvals_waiting: 0,
    };
    expect(draftToBody(draftFrom(saved))).toEqual(draftToBody({ ...emptyDraft(), name: "Guests", scope: "role", scopeId: "r1", transferAmount: 5, period: "week", actions: ["prefer_local", "require_approval"] }));
  });
});

describe("exhaustion actions", () => {
  it("moves actions within the ordered list", () => {
    expect(moveAction(["prefer_local", "emergency", "block_cloud"], 1, -1)).toEqual(["emergency", "prefer_local", "block_cloud"]);
    expect(moveAction(["prefer_local", "emergency"], 0, -1)).toEqual(["prefer_local", "emergency"]);
    expect(moveAction(["prefer_local", "emergency"], 1, 1)).toEqual(["prefer_local", "emergency"]);
  });

  it("describes what happens in order, ending with a refusal unless a stop comes first", () => {
    expect(describeActions(["prefer_local", "disable_prefetch"])).toEqual(["Play a copy on this server", "Turn off prefetching", "Refuse the stream"]);
    expect(describeActions(["require_approval", "emergency"])).toEqual(["Ask an administrator"]);
    expect(describeActions([])).toEqual(["Refuse the stream"]);
  });
});

describe("counters and links", () => {
  it("shows how much of a counter is used, granted bytes included", () => {
    expect(usedShare({ limit_bytes: 100, granted_bytes: 100, used_bytes: 50 })).toBe(0.25);
    expect(usedShare({ limit_bytes: 100, granted_bytes: 0, used_bytes: 150 })).toBe(1);
    expect(usedShare({ limit_bytes: null, granted_bytes: 0, used_bytes: 5 })).toBeNull();
    expect(subjectLabel({ subject: "*", user: null })).toBe("Everyone together");
    expect(subjectLabel({ subject: "user:1", user: { id: "1", username: "alex", display_name: "Alex" } })).toBe("Alex");
    expect(subjectLabel({ subject: "user:1", user: null })).toBe("A deleted account");
  });

  it("warns about signed links valid for more than an hour, honestly", () => {
    expect(linkLifetimeWarning(3600, "direct")).toBeNull();
    expect(linkLifetimeWarning(7200, "proxied")).toBeNull();
    const warning = linkLifetimeWarning(7200, "direct");
    expect(warning).toContain("works for anyone who has it until it expires");
    expect(warning).toContain("can’t revoke it early");
    expect(linkLifetimeWarning(7200, "auto")).not.toBeNull();
  });
});

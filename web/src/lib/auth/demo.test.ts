import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { MeResponse } from "@/lib/api/types";
import { DEMO_REASON, demoEndTime, demoRestriction, demoTimeLeft, guestDemo, isDemoRestricted } from "./demo";

const restricted = { uploads: "Uploading files (playlist covers)", account: "Passwords, email…" };
const guest: MeResponse["features"] = {
  offline_downloads: false,
  webhooks: true,
  single_sign_on: false,
  demo: { guest: true, expires_at: "2026-11-28T15:00:00Z", guest_hours: 3, restricted },
};
const operator: MeResponse["features"] = {
  offline_downloads: true,
  webhooks: true,
  single_sign_on: false,
  demo: { guest: false, expires_at: null, guest_hours: 3, restricted: {} },
};

describe("guestDemo", () => {
  it("is the demo state for guests only", () => {
    expect(guestDemo(guest)?.guest_hours).toBe(3);
    expect(guestDemo(operator)).toBeNull();
    expect(guestDemo({ offline_downloads: true, webhooks: true, single_sign_on: false, demo: null })).toBeNull();
    expect(guestDemo(undefined)).toBeNull();
    expect(guestDemo(null)).toBeNull();
  });
});

describe("demoRestriction", () => {
  it("labels exactly the restricted features of a guest", () => {
    expect(demoRestriction(guest, "uploads")).toBe(DEMO_REASON);
    expect(demoRestriction(guest, "account")).toBe("Not available in the demo");
    expect(demoRestriction(guest, "outbound")).toBeNull();
  });

  it("never labels the operator's own accounts or servers without demo mode", () => {
    expect(demoRestriction(operator, "uploads")).toBeNull();
    expect(demoRestriction(null, "uploads")).toBeNull();
    // a guest flag with a restricted map is what counts, not a stray key on the operator's map
    expect(demoRestriction({ ...operator!, demo: { ...operator!.demo!, restricted } }, "uploads")).toBeNull();
  });
});

describe("isDemoRestricted", () => {
  it("recognizes 403 demo_restricted only", () => {
    expect(isDemoRestricted(new ApiError({ status: 403, code: "demo_restricted", message: "Not available in the demo: Uploading files." }))).toBe(true);
    expect(isDemoRestricted(new ApiError({ status: 403, code: "forbidden", message: "No." }))).toBe(false);
    expect(isDemoRestricted(new Error("demo_restricted"))).toBe(false);
  });
});

describe("demoTimeLeft", () => {
  const now = Date.parse("2026-11-28T12:19:00Z");
  it("says hours and minutes", () => {
    expect(demoTimeLeft("2026-11-28T15:00:00Z", now)).toBe("2 h 41 min");
    expect(demoTimeLeft("2026-11-28T14:19:00Z", now)).toBe("2 h");
    expect(demoTimeLeft("2026-11-28T12:30:30Z", now)).toBe("11 min");
    expect(demoTimeLeft("2026-11-28T12:19:30Z", now)).toBe("less than a minute");
  });

  it("is null once the time is up or without a date", () => {
    expect(demoTimeLeft("2026-11-28T12:00:00Z", now)).toBeNull();
    expect(demoTimeLeft(null, now)).toBeNull();
    expect(demoTimeLeft("not a date", now)).toBeNull();
  });
});

describe("demoEndTime", () => {
  it("is a clock time today and adds the day otherwise", () => {
    const now = new Date(2026, 10, 28, 12, 0).getTime();
    const today = new Date(2026, 10, 28, 15, 5).toISOString();
    const tomorrow = new Date(2026, 10, 29, 1, 5).toISOString();
    expect(demoEndTime(today, now, "en-US")).toBe("3:05 PM");
    expect(demoEndTime(tomorrow, now, "en-US")).toBe("Sun 1:05 AM");
  });
});

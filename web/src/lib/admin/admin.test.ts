import { describe, expect, it } from "vitest";
import { validateWebhook, webhookStatus, categoriesSummary } from "@/lib/notifications/webhooks";
import { formatStorage, formatTileCount, isRestricted, ofTotal, restrictionsEqual, restrictionsFromForm, restrictionsSummary, taskLabel } from "./admin";

describe("overview formatting", () => {
  it("formats storage in binary units", () => {
    expect(formatStorage(0)).toBe("0 B");
    expect(formatStorage(null)).toBe("0 B");
    expect(formatStorage(512)).toBe("512 B");
    expect(formatStorage(1536)).toBe("1.5 KB");
    expect(formatStorage(5 * 1024 ** 3)).toBe("5 GB");
    expect(formatStorage(1.25 * 1024 ** 4)).toBe("1.3 TB");
    expect(formatStorage(250 * 1024 ** 2)).toBe("250 MB");
  });

  it("formats counts and task names", () => {
    expect(formatTileCount(950)).toBe("950");
    expect(formatTileCount(12400)).toBe("12,400");
    expect(formatTileCount(1_250_000)).toBe("1.3M");
    expect(formatTileCount(undefined)).toBe("—");
    expect(ofTotal(3, 12)).toBe("3 of 12");
    expect(taskLabel("library.scan_roots")).toBe("Library · scan roots");
    expect(taskLabel("maintenance")).toBe("Maintenance");
  });
});

describe("content restrictions", () => {
  it("maps the form to the saved shape, keeping only known folders in server order", () => {
    expect(restrictionsFromForm(true, ["b", "x", "a"], ["a", "b", "c"])).toEqual({ hide_explicit: true, library_root_ids: ["a", "b"] });
    expect(restrictionsFromForm(false, [], ["a"])).toEqual({ hide_explicit: false, library_root_ids: [] });
  });

  it("detects changes and restricted users", () => {
    expect(restrictionsEqual({ hide_explicit: false, library_root_ids: ["a", "b"] }, { hide_explicit: false, library_root_ids: ["b", "a"] })).toBe(true);
    expect(restrictionsEqual(undefined, { hide_explicit: false, library_root_ids: [] })).toBe(true);
    expect(restrictionsEqual(undefined, { hide_explicit: true, library_root_ids: [] })).toBe(false);
    expect(isRestricted(undefined)).toBe(false);
    expect(isRestricted({ hide_explicit: false, library_root_ids: [] })).toBe(false);
    expect(isRestricted({ hide_explicit: true, library_root_ids: [] })).toBe(true);
    expect(isRestricted({ hide_explicit: false, library_root_ids: ["a"] })).toBe(true);
    expect(restrictionsSummary({ hide_explicit: true, library_root_ids: ["a"] }, { a: "Kids" })).toBe("Explicit tracks hidden · only Kids");
    expect(restrictionsSummary({ hide_explicit: false, library_root_ids: ["a", "b", "c"] })).toBe("3 folders only");
  });
});

describe("webhook form", () => {
  const base = { name: "Family", kind: "discord" as const, url: "https://discord.com/api/webhooks/123456789/abc_DEF-123", categories: [] };
  it("accepts valid Discord and generic webhooks", () => {
    expect(validateWebhook(base)).toEqual({});
    expect(validateWebhook({ ...base, url: "https://canary.discord.com/api/webhooks/1/x" })).toEqual({});
    expect(validateWebhook({ ...base, url: "https://discordapp.com/api/webhooks/1/x" })).toEqual({});
    expect(validateWebhook({ ...base, kind: "generic", url: "https://hooks.example.com/sonara" })).toEqual({});
  });

  it("rejects missing names and wrong addresses", () => {
    expect(validateWebhook({ ...base, name: " " }).name).toBeTruthy();
    expect(validateWebhook({ ...base, name: "x".repeat(101) }).name).toMatch(/100/);
    expect(validateWebhook({ ...base, url: "" }).url).toBeTruthy();
    expect(validateWebhook({ ...base, url: "https://example.com/api/webhooks/1/x" }).url).toMatch(/Discord/);
    expect(validateWebhook({ ...base, kind: "generic", url: "ftp://example.com" }).url).toBeTruthy();
    expect(validateWebhook({ ...base, kind: "generic", url: "not a url" }).url).toBeTruthy();
    // Editing keeps the stored address when the field is empty.
    expect(validateWebhook({ ...base, url: "" }, true)).toEqual({});
  });

  it("states the delivery status honestly", () => {
    expect(webhookStatus({ enabled: false, failures: 5, last_status: "failed", last_error: "x" }).label).toBe("Turned off after repeated failures");
    expect(webhookStatus({ enabled: false, failures: 0, last_status: null, last_error: null }).label).toBe("Off");
    expect(webhookStatus({ enabled: true, failures: 0, last_status: "ok", last_error: null }).label).toBe("Working");
    expect(webhookStatus({ enabled: true, failures: 2, last_status: "failed", last_error: "boom" }).tone).toBe("error");
    expect(webhookStatus({ enabled: true, failures: 0, last_status: null, last_error: null }).label).toBe("Nothing sent yet");
    expect(categoriesSummary([], {})).toBe("All categories");
    expect(categoriesSummary(["playlists"], { playlists: "Playlists" })).toBe("Playlists");
  });
});

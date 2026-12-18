import { afterEach, describe, expect, it, vi } from "vitest";
import { DESTINATION_ROUTES } from "@/lib/workspace/workspace";
import { opsKeys, vaultApi, vaultKeys } from "./api";
import { BUILT as OPS } from "./built/ops";
import { fileSlug, policyFileContent, saveTextFile } from "./download";
import { formatCount, formatInZone, formatMinutes, formatMoney, formatSeconds, jobCounters, jobFraction, waitingDetail } from "./format";
import { alertLink, humanize, jobStatusText, label, OPERATION_KIND_LABELS, REQUIREMENT_LABELS } from "./labels";
import { activeVaultSection, BUILT_PAGES, canUseVault, groupedVaultSections, VAULT_SECTIONS, vaultLanding, vaultPageBuilt, visibleVaultSections, type VaultPageKey } from "./nav";
import { draftProblems, emptyPolicy, fromPolicy, policyBody, scheduleBody, serverProblems } from "./policy-form";
import { passphraseRules, settingsBody, settingsDraft, settingsProblems } from "./settings-form";
import type { VaultPolicy, VaultSettings } from "./types";

const person = (...permissions: string[]) => ({ permissions });
const ALL: ReadonlySet<VaultPageKey> = new Set(VAULT_SECTIONS.map((s) => s.key));
const OPS_ONLY: ReadonlySet<VaultPageKey> = new Set(Object.keys(OPS) as VaultPageKey[]);

describe("Vault navigation", () => {
  it("lists W1's pages as built and leaves W2's to its own file", () => {
    for (const s of VAULT_SECTIONS) if (s.owner === "W1") expect(BUILT_PAGES.has(s.key)).toBe(true);
    expect(Object.keys(OPS).sort()).toEqual(VAULT_SECTIONS.filter((s) => s.owner === "W1").map((s) => s.key).sort());
    expect(vaultPageBuilt("overview")).toBe(true);
    expect(vaultPageBuilt("explorer", OPS_ONLY)).toBe(false);
  });

  it("needs vault.use for the center and each page's own permission for its section", () => {
    expect(canUseVault(person("vault.manage"))).toBe(false);
    expect(visibleVaultSections(person("vault.manage"), ALL)).toEqual([]);
    const user = visibleVaultSections(person("vault.use"), ALL).map((s) => s.key);
    // the Explorer's "what changed between two dates" is for everyone with vault.use; listing points needs vault.restore
    expect(user).toEqual(["jobs", "explorer", "recycleBin", "revisions", "restores", "operations", "settings"]);
    const restorer = visibleVaultSections(person("vault.use", "vault.restore"), ALL).map((s) => s.key);
    expect(restorer).toContain("points");
    expect(restorer).toContain("explorer");
    expect(restorer).not.toContain("overview");
    expect(visibleVaultSections(person("vault.use", "vault.manage"), ALL)).toHaveLength(VAULT_SECTIONS.length - 1);
  });

  it("hides sections that aren't built", () => {
    const keys = visibleVaultSections(person("vault.use", "vault.restore", "vault.manage"), OPS_ONLY).map((s) => s.key);
    expect(keys).not.toContain("explorer");
    expect(keys).not.toContain("recycleBin");
    expect(keys).toContain("overview");
  });

  it("groups sections in order and drops empty groups", () => {
    const groups = groupedVaultSections(visibleVaultSections(person("vault.use"), OPS_ONLY));
    expect(groups.map((g) => g.label)).toEqual(["Backups", "Health and reports", "Settings"]);
    expect(groups[0].sections.map((s) => s.label)).toEqual(["Active jobs"]);
  });

  it("sends people without the overview to the first section they may open", () => {
    expect(vaultLanding(person("vault.use", "vault.manage"), ALL)).toBe("/vault");
    expect(vaultLanding(person("vault.use"), OPS_ONLY)).toBe("/vault/jobs");
    expect(vaultLanding(person("vault.use", "vault.restore"), ALL)).toBe("/vault/points");
    expect(vaultLanding(person(), ALL)).toBeNull();
  });

  it("marks the section a path belongs to", () => {
    const sections = visibleVaultSections(person("vault.use", "vault.restore", "vault.manage"), ALL);
    expect(activeVaultSection("/vault", sections)).toBe("/vault");
    expect(activeVaultSection("/vault/", sections)).toBe("/vault");
    expect(activeVaultSection("/vault/points/abc", sections)).toBe("/vault/points");
    expect(activeVaultSection("/vault/policies/new", sections)).toBe("/vault/policies");
    expect(activeVaultSection("/vault/pointsx", sections)).toBeNull();
    expect(activeVaultSection("/vault", visibleVaultSections(person("vault.use"), ALL))).toBeNull();
  });

  it("is reachable from the sidebar (`vault`) and the old Backups destination", () => {
    expect(DESTINATION_ROUTES.vault).toBe("/vault");
    expect(DESTINATION_ROUTES["admin-backups"]).toBe("/vault");
  });
});

describe("query keys", () => {
  it("keeps every operations key under a realtime root", () => {
    expect(opsKeys.jobList({ status: "running" }).slice(0, 2)).toEqual(vaultKeys.jobs);
    expect(opsKeys.pointList({}).slice(0, 2)).toEqual(vaultKeys.points);
    expect(opsKeys.verifications("p").slice(0, 3)).toEqual([...vaultKeys.point("p")]);
    expect(opsKeys.retention(null)).toEqual(["vault", "points", "retention", "all"]);
    for (const key of [opsKeys.keys, opsKeys.settings, opsKeys.protection, opsKeys.notifications, opsKeys.policies, opsKeys.destinations]) expect(key[0]).toBe("vault");
  });

  it("has no fetcher that could keep the recovery kit in a query cache", () => {
    // the kit is a POST answered once; nothing in opsKeys names it
    expect(Object.keys(opsKeys).some((k) => /kit/i.test(k))).toBe(false);
    expect(typeof vaultApi.recoveryKit).toBe("function");
  });
});

describe("labels", () => {
  it("falls back to the key in words for values it doesn't know", () => {
    expect(humanize("rolled_back")).toBe("Rolled back");
    expect(humanize("tracks.purge")).toBe("Tracks purge");
    expect(label(REQUIREMENT_LABELS, "best_effort")).toBe("Best effort");
    expect(label(REQUIREMENT_LABELS, "something_new")).toBe("Something new");
    expect(label(REQUIREMENT_LABELS, null)).toBe("");
    expect(label(OPERATION_KIND_LABELS, "toString")).toBe("ToString");
  });

  it("says why a job waits, and when it's being cancelled or paused", () => {
    expect(jobStatusText({ status: "waiting", waiting_for: "key_not_exported" })).not.toBe("Waiting");
    expect(jobStatusText({ status: "running", waiting_for: null, cancel_requested: true })).toBe("Cancelling");
    expect(jobStatusText({ status: "running", waiting_for: null, pause_requested: true })).toBe("Pausing");
    expect(jobStatusText({ status: "completed", waiting_for: null })).toBe("Completed");
  });

  it("links each alert to where it's acted on", () => {
    expect(alertLink({ kind: "backup_failed", subject_type: "policy", subject_id: "p1" })).toEqual({ href: "/vault/policies/p1", label: "Open the policy" });
    expect(alertLink({ kind: "backup_failed", subject_type: null, subject_id: null })?.href).toBe("/vault/jobs");
    expect(alertLink({ kind: "verification_failed", subject_type: "point", subject_id: "x" })?.href).toBe("/vault/points/x");
    expect(alertLink({ kind: "key_not_exported", subject_type: "vault_key", subject_id: "vk_1" })?.href).toBe("/vault/settings#keys");
    expect(alertLink({ kind: "protection_blocked", subject_type: "operation_kind", subject_id: "tracks.purge" })?.href).toBe("/vault/operations?kind=tracks.purge");
    // restore tests only link to their page once it's built
    expect(alertLink({ kind: "restore_test_failed", subject_type: "policy", subject_id: "p1" })?.href).toBe("/vault/policies/p1");
    expect(alertLink({ kind: "restore_test_failed", subject_type: "policy", subject_id: "p1" }, true)?.href).toBe("/vault/restore-tests");
    expect(alertLink({ kind: "restore_test_failed", subject_type: null, subject_id: null })).toBeNull();
    expect(alertLink({ kind: "brand_new", subject_type: null, subject_id: null })).toBeNull();
  });
});

describe("formatting", () => {
  it("formats durations, counts and money, with a dash when unknown", () => {
    expect(formatMinutes(45)).toBe("45 min");
    expect(formatMinutes(125)).toBe("2 h 5 min");
    expect(formatMinutes(1440 + 240)).toBe("1 day 4 h");
    expect(formatMinutes(null)).toBe("—");
    expect(formatSeconds(40)).toBe("40 s");
    expect(formatSeconds(0.2)).toBe("1 s");
    expect(formatSeconds(5400)).toBe("1 h 30 min");
    expect(formatCount(12345)).toBe("12,345");
    expect(formatCount(undefined)).toBe("—");
    expect(formatMoney("1.2", "EUR")).toBe("€1.20");
    expect(formatMoney(3, "XYZ1")).toBe("3.00 XYZ1");
    expect(formatMoney(null, "USD")).toBe("—");
  });

  it("shows times in the policy's zone and survives an unknown one", () => {
    expect(formatInZone("2026-12-11T03:00:00Z", "UTC")).toMatch(/3:00/);
    expect(formatInZone("2026-12-11T03:00:00Z", "Not/AZone")).not.toBe("—");
    expect(formatInZone(null, "UTC")).toBe("—");
  });

  it("shows a backup's progress only from what it reported", () => {
    expect(jobFraction({ kind: "backup", progress: {} })).toBeNull();
    expect(jobFraction({ kind: "verify", progress: { assets_total: 10, assets_done: 5 } })).toBeNull();
    expect(jobFraction({ kind: "backup", progress: { assets_total: 10, assets_done: 10, destinations: 2 } })).toBe(0.5);
    expect(jobFraction({ kind: "backup", progress: { assets_total: 10, assets_done: 99 } })).toBe(1);
    const counters = jobCounters({ progress: { phase: "destinations", dest_index: 0, destinations: 2, bytes_new: 2048, cursor: "x", to_key_id: "vk_2", note: "text" } });
    expect(counters.map((c) => c.key)).toEqual(["phase", "dest_index", "destinations", "bytes_new"]);
    expect(counters[1].value).toBe("1 of 2");
    expect(counters[3].value).toMatch(/KB/);
    expect(waitingDetail({ result: { waiting_detail: "  " } })).toBeNull();
    expect(waitingDetail({ result: { waiting_detail: "Waiting for the S3 bucket" } })).toBe("Waiting for the S3 bucket");
  });
});

describe("policy form", () => {
  it("starts a new policy that only needs a name and a destination", () => {
    const draft = emptyPolicy();
    expect(Object.keys(draftProblems(draft)).sort()).toEqual(["destination_ids", "name"]);
    expect(draftProblems({ ...draft, name: "Nightly", destination_ids: ["d"] })).toEqual({});
    expect(draftProblems({ ...draft, name: "Nightly", enabled: false })).toEqual({});
  });

  it("checks what the server would refuse", () => {
    const base = { ...emptyPolicy(), name: "N", destination_ids: ["d"] };
    expect(draftProblems({ ...base, categories: ["audio"] }).categories).toMatch(/can’t hold/);
    expect(draftProblems({ ...base, backup_type: "media", categories: ["database"] }).categories).toMatch(/media/);
    expect(draftProblems({ ...base, retention: {} }).retention).toBeDefined();
    expect(draftProblems({ ...base, retention: { within_days: 30 } }).retention).toBeUndefined();
    expect(draftProblems({ ...base, retention: { last: -1 } }).retention).toBeUndefined();
    expect(draftProblems({ ...base, schedule: { mode: "interval" } })["schedule.every_minutes"]).toBeDefined();
    expect(draftProblems({ ...base, schedule: { mode: "cron", cron: " " } })["schedule.cron"]).toBeDefined();
    expect(draftProblems({ ...base, needs_review: true }).enabled).toBeDefined();
  });

  it("sends only the schedule keys a mode uses", () => {
    expect(scheduleBody({ mode: "manual", time: "01:00", jitter_s: 5 })).toEqual({ mode: "manual", timezone: null, catch_up: true });
    expect(scheduleBody({ mode: "weekly", time: "", days: [], timezone: " Europe/Berlin ", jitter_s: Number.NaN, minute: 4 })).toEqual({
      mode: "weekly", timezone: "Europe/Berlin", catch_up: true, jitter_s: 0, time: "03:00", days: ["sun"],
    });
    expect(scheduleBody({ mode: "hourly", minute: 15 }).minute).toBe(15);
    expect(scheduleBody({ mode: "cron", cron: " 0 3 * * * " }).cron).toBe("0 3 * * *");
    expect(scheduleBody({ mode: "quarterly", time: "04:00", month: 6 })).toEqual({ mode: "quarterly", timezone: null, catch_up: true, jitter_s: 0, time: "04:00", day_of_month: 1, month_of_quarter: 1 });
    expect(scheduleBody({ mode: "yearly", month: 6, day_of_month: 31, month_of_quarter: 2 })).toEqual({ mode: "yearly", timezone: null, catch_up: true, jitter_s: 0, time: "03:00", day_of_month: 31, month: 6 });
  });

  it("drops empty numbers and copies a policy's fields", () => {
    const body = policyBody({ ...emptyPolicy(), name: "  Nightly ", description: " ", retention: { daily: 7, weekly: Number.NaN }, limits: { currency: " eur " }, rpo_minutes: Number.NaN, library_root_ids: [] });
    expect(body.name).toBe("Nightly");
    expect(body.description).toBeNull();
    expect(body.retention).toEqual({ daily: 7 });
    expect(body.limits).toEqual({ currency: "EUR" });
    expect(body.rpo_minutes).toBeNull();
    expect(body.library_root_ids).toBeNull();
    const policy = { ...emptyPolicy(), id: "p", name: "Saved", retention: { daily: 3 } } as unknown as VaultPolicy;
    const draft = fromPolicy(policy);
    draft.retention.daily = 9;
    expect(policy.retention.daily).toBe(3);
    expect(serverProblems({ "body.schedule.time": ["bad", "worse"] })).toEqual({ "schedule.time": "bad worse" });
  });
});

describe("settings form", () => {
  const settings: VaultSettings = {
    timezone: "UTC", max_concurrent_jobs: 1, operation_destination_id: null, operation_points_days: 30, operation_point_max_age_min: 60, protection: { "tracks.purge": "off" },
    recycle_bin_days: 30, recycle_bin_purge_files: false, revision_days: 365, revision_max_per_entity: 100, revision_window_min: 10, metadata_history_days: 0,
    notification_min_severity: "info", digest_frequency: "off", weekly_report: true,
  };

  it("edits everything but the protection rules, and sends them back as they are now", () => {
    const draft = settingsDraft(settings);
    expect("protection" in draft).toBe(false);
    expect(settingsProblems(draft)).toEqual({});
    const body = settingsBody({ ...settings, protection: { "tracks.purge": "required" } }, { ...draft, timezone: " Europe/Berlin ", recycle_bin_days: 60 });
    expect(body.protection).toEqual({ "tracks.purge": "required" });
    expect(body.timezone).toBe("Europe/Berlin");
    expect(body.recycle_bin_days).toBe(60);
  });

  it("checks the server's ranges", () => {
    const draft = settingsDraft(settings);
    const problems = settingsProblems({ ...draft, timezone: "not a zone", max_concurrent_jobs: 5, revision_window_min: 0, metadata_history_days: Number.NaN, recycle_bin_days: 1.5 });
    expect(Object.keys(problems).sort()).toEqual(["max_concurrent_jobs", "metadata_history_days", "recycle_bin_days", "timezone"]);
    expect(problems.max_concurrent_jobs).toBe("Enter a whole number from 1 to 4.");
  });

  it("checks the recovery passphrase like the server", () => {
    const met = (p: string, user = "zoey") => Object.fromEntries(passphraseRules(p, user).map((r) => [r.id, r.met]));
    expect(met("")).toEqual({ length: false, distinct: false, digits: false, username: false });
    expect(met("aaaaaaaaaaaaaa").distinct).toBe(false);
    expect(met("123456789012345").digits).toBe(false);
    expect(met("my zoey passphrase").username).toBe(false);
    expect(Object.values(met("correct horse battery"))).toEqual([true, true, true, true]);
    expect(met("x".repeat(1025)).length).toBe(false);
  });
});

describe("files", () => {
  afterEach(() => vi.restoreAllMocks());

  it("makes safe file names and reads an exported policy", () => {
    expect(fileSlug("Nightly backups!")).toBe("nightly-backups");
    expect(fileSlug("…")).toBe("policy");
    expect(policyFileContent({ kind: "backup_policy", content: { name: "A" } })).toEqual({ name: "A" });
    expect(policyFileContent({ name: "B" })).toEqual({ name: "B" });
  });

  it("downloads text without keeping it", () => {
    vi.useFakeTimers();
    const create = vi.fn(() => "blob:1");
    const revoke = vi.fn();
    Object.assign(URL, { createObjectURL: create, revokeObjectURL: revoke });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    saveTextFile("kit.txt", "secret");
    expect(click).toHaveBeenCalledOnce();
    expect(document.querySelector("a[download]")).toBeNull();
    vi.advanceTimersByTime(1000);
    expect(revoke).toHaveBeenCalledWith("blob:1");
    vi.useRealTimers();
  });
});

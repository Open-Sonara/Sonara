import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Permission } from "@/lib/api/types";
import { qualityKeys } from "./api";
import {
  assetRole,
  backupDeletion,
  backupDeletionText,
  backupPlace,
  backupRestorable,
  backupTone,
  canCancelUpgrade,
  canMakePreferred,
  canRestore,
  cleanupConfirmation,
  cleanupPlanOf,
  formatOf,
  jobPercent,
  jobStatusText,
  keepReasonLabel,
  keptByReason,
  lifecycleApi,
  lifecycleKeys,
  restorableBackup,
  retentionText,
  seesLocations,
  summaryCounts,
  type QualityAsset,
  type QualityBackup,
} from "./lifecycle";
import type { QualityJob } from "./types";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const record =
    (method: string) =>
    (path: string, bodyOrOptions?: unknown) => {
      calls.push({ method, path, body: method === "get" || method === "delete" ? undefined : bodyOrOptions });
      return Promise.resolve({});
    };
  return { api: { get: record("get"), post: record("post"), put: record("put"), patch: record("patch"), delete: record("delete") } };
});

beforeEach(() => {
  calls.length = 0;
});

const user = (...permissions: Permission[]) => ({ permissions });
const TRACK = "00000000-0000-7000-8000-000000000001";

function backup(overrides: Partial<QualityBackup> = {}): QualityBackup {
  return {
    id: "b1",
    audio_file_id: "a1",
    track_id: TRACK,
    track_title: "Song",
    replacement_audio_file_id: "a2",
    location_id: "l1",
    location_name: "Backup disk",
    vault_backed: false,
    state: "verified",
    protection: "protected",
    protected: true,
    retain_until: "2027-03-04T00:00:00Z",
    reason: "upgrade",
    policy: { strategy: "replace_with_backup", retention: "90d", days: 90 },
    size_bytes: 8_000_000,
    source_sha256: "ab",
    backup_sha256: "ab",
    verified_at: "2026-12-04T10:00:00Z",
    verify_ok: true,
    same_device: false,
    original_tier: null,
    original_quality: { codec: "mp3", bitrate_kbps: 320, lossless: false },
    created_at: "2026-12-04T10:00:00Z",
    updated_at: "2026-12-04T10:00:00Z",
    restored_at: null,
    deleted_at: null,
    created_by_id: null,
    job_id: null,
    reachable: true,
    ...overrides,
  };
}

function asset(overrides: Partial<QualityAsset> = {}): QualityAsset {
  return {
    id: "a1",
    track_id: TRACK,
    status: "present",
    status_detail: null,
    preferred: false,
    primary: false,
    superseded_by_id: null,
    codec: "flac",
    container: "flac",
    bitrate_kbps: 900,
    sample_rate_hz: 96000,
    bit_depth: 24,
    channels: 2,
    duration_ms: 200_000,
    size_bytes: 40_000_000,
    lossless: true,
    integrity_status: "ok",
    integrity_level: "full_decode",
    integrity_checked_at: null,
    authenticity: null,
    source: null,
    summary: {},
    library_root: { id: "r1", name: "Music", read_only: false },
    acquired_at: null,
    created_at: "2026-12-04T10:00:00Z",
    copies: [],
    backups: [],
    ...overrides,
  };
}

function job(overrides: Partial<QualityJob> = {}): QualityJob {
  return {
    id: "j1",
    kind: "upgrade",
    state: "running",
    step: "backing_up",
    waiting_for: null,
    track_id: TRACK,
    audio_file_id: null,
    candidate_id: "c1",
    created_by_id: null,
    progress: null,
    params: {},
    result: {},
    error: null,
    attempts: 1,
    next_attempt_at: null,
    expires_at: null,
    created_at: "2026-12-04T10:00:00Z",
    started_at: null,
    finished_at: null,
    updated_at: "2026-12-04T10:00:00Z",
    ...overrides,
  };
}

describe("the lifecycle client", () => {
  it("calls the QL routes", async () => {
    await lifecycleApi.trackAssets(TRACK);
    await lifecycleApi.setPreferred(TRACK, "a2");
    await lifecycleApi.setPreferred(TRACK, null);
    await lifecycleApi.cancelUpgrade("c1");
    await lifecycleApi.rollbackPreview(TRACK, { backup_id: "b1" });
    await lifecycleApi.rollback(TRACK, { audio_file_id: "a1", retire_current: true });
    await lifecycleApi.backups({ state: "expired", limit: 50 });
    await lifecycleApi.backupSummary();
    await lifecycleApi.verifyBackup("b1");
    await lifecycleApi.restoreBackup("b1");
    await lifecycleApi.deleteBackup("b1");
    await lifecycleApi.cleanupPreview({ expired_only: true });
    await lifecycleApi.cleanupConfirm("j1", true);
    expect(calls).toEqual([
      { method: "get", path: `/tracks/${TRACK}/audio-files?include_retired=true`, body: undefined },
      { method: "put", path: `/tracks/${TRACK}/preferred-audio-file`, body: { audio_file_id: "a2" } },
      { method: "put", path: `/tracks/${TRACK}/preferred-audio-file`, body: { audio_file_id: null } },
      { method: "post", path: "/quality/upgrades/c1/cancel", body: undefined },
      { method: "get", path: `/tracks/${TRACK}/quality/rollback-preview?backup_id=b1`, body: undefined },
      { method: "post", path: `/tracks/${TRACK}/quality/rollback`, body: { audio_file_id: "a1", retire_current: true } },
      { method: "get", path: "/quality/backups?state=expired&limit=50", body: undefined },
      { method: "get", path: "/quality/backups/summary", body: undefined },
      { method: "post", path: "/quality/backups/b1/verify", body: undefined },
      { method: "post", path: "/quality/backups/b1/restore", body: undefined },
      { method: "delete", path: "/quality/backups/b1?confirm=true", body: undefined },
      { method: "post", path: "/quality/backups/cleanup-preview", body: { filters: { expired_only: true } } },
      { method: "post", path: "/quality/backups/cleanup-confirm", body: { job_id: "j1", confirm_large: true } },
    ]);
  });

  it("keeps its query keys under the Quality roots the real-time handler refreshes", () => {
    expect(lifecycleKeys.assets(TRACK).slice(0, 3)).toEqual([...qualityKeys.track(TRACK)]);
    expect(lifecycleKeys.backups({ state: "failed" }).slice(0, 2)).toEqual([...qualityKeys.backups]);
    expect(lifecycleKeys.backupSummary.slice(0, 2)).toEqual([...qualityKeys.backups]);
  });
});

describe("assets", () => {
  it("describes formats without guessing", () => {
    expect(formatOf(asset())).toBe("FLAC · 24-bit · 96 kHz");
    expect(formatOf({ codec: "mp3", bitrate_kbps: 320, lossless: false })).toBe("MP3 · 320 kbps");
    expect(formatOf({ codec: "flac", lossless: true, sample_rate_hz: 44100, bit_depth: 16 })).toBe("FLAC · 16-bit · 44.1 kHz");
    expect(formatOf({})).toBe("Unknown format");
    expect(formatOf(null)).toBe("Unknown format");
  });

  it("names each asset's role", () => {
    expect(assetRole(asset({ primary: true }))).toBe("playing");
    expect(assetRole(asset())).toBe("available");
    expect(assetRole(asset({ status: "retired" }))).toBe("previous");
    expect(assetRole(asset({ status: "missing" }))).toBe("missing");
    expect(assetRole(asset({ status: "trashed" }))).toBe("trashed");
    expect(assetRole(asset({ status: "trashed", primary: true }))).toBe("trashed");
  });

  it("offers Make preferred and Restore only where they work, to people who manage quality", () => {
    const manager = user("quality.use", "quality.manage");
    const viewer = user("quality.use");
    expect(canMakePreferred(asset(), manager)).toBe(true);
    expect(canMakePreferred(asset(), viewer)).toBe(false);
    expect(canMakePreferred(asset({ primary: true }), manager)).toBe(false);
    expect(canMakePreferred(asset({ status: "retired" }), manager)).toBe(false);
    expect(canMakePreferred(asset(), manager, true)).toBe(false);
    const retired = asset({ status: "retired", backups: [backup()] });
    expect(restorableBackup(retired)?.id).toBe("b1");
    expect(canRestore(retired, manager)).toBe(true);
    expect(canRestore(retired, viewer)).toBe(false);
    expect(canRestore(retired, manager, true)).toBe(false);
    expect(canRestore(asset({ status: "retired" }), manager)).toBe(false);
    expect(canRestore(asset({ status: "retired", backups: [backup({ state: "failed", verify_ok: false })] }), manager)).toBe(false);
    expect(restorableBackup(asset({ backups: [backup({ state: "deleted" }), backup({ id: "b2", state: "expired" })] }))?.id).toBe("b2");
  });
});

describe("jobs in progress", () => {
  it("says what an upgrade or rollback is doing", () => {
    expect(jobStatusText(job())).toBe("Backing up the current file");
    expect(jobStatusText(job({ state: "waiting", waiting_for: "backup_location" }))).toMatch(/backup location/);
    expect(jobStatusText(job({ state: "waiting", waiting_for: "storage" }))).toBe("Waiting for storage to be reachable again");
    expect(jobStatusText(job({ state: "failed", error: "The new file failed its integrity check." }))).toBe("The new file failed its integrity check.");
    expect(jobStatusText(job({ kind: "rollback", state: "completed" }))).toBe("Previous file restored");
    expect(jobStatusText(job({ state: "queued", step: null }))).toBe("Waiting for a worker");
  });

  it("measures progress from the step", () => {
    expect(jobPercent(job({ step: "validating" }))).toBe(0);
    expect(jobPercent(job({ step: "backing_up" }))).toBeGreaterThan(jobPercent(job({ step: "verifying" })) ?? 100);
    expect(jobPercent(job({ kind: "rollback", step: "switching" }))).toBe(40);
    expect(jobPercent(job({ state: "completed" }))).toBe(100);
    expect(jobPercent(job({ kind: "analyze", step: null }))).toBeNull();
  });

  it("allows cancelling an upgrade until it switched files", () => {
    expect(canCancelUpgrade(job())).toBe(true);
    expect(canCancelUpgrade(job({ state: "waiting", step: "awaiting_approval" }))).toBe(true);
    expect(canCancelUpgrade(job({ step: "refreshing" }))).toBe(false);
    expect(canCancelUpgrade(job({ state: "completed" }))).toBe(false);
    expect(canCancelUpgrade(job({ kind: "rollback" }))).toBe(false);
    expect(canCancelUpgrade(job({ candidate_id: null }))).toBe(false);
  });
});

describe("backups", () => {
  const now = new Date("2026-12-04T12:00:00Z");

  it("describes retention", () => {
    expect(retentionText(backup(), now)).toBe("Protected until 2027-03-04");
    expect(retentionText(backup({ protection: "standard", protected: false }), now)).toBe("Kept until 2027-03-04");
    expect(retentionText(backup({ retain_until: "2026-12-01T00:00:00Z" }), now)).toBe("Retention ended");
    expect(retentionText(backup({ retain_until: null, policy: { keep_versions: 1 } }), now)).toBe("Kept while it’s the newest backup");
    expect(retentionText(backup({ retain_until: null, policy: { keep_versions: 3 } }), now)).toBe("Kept while it’s one of the 3 newest backups");
    expect(retentionText(backup({ retain_until: null, policy: { original: true } }), now)).toMatch(/original file/);
    expect(retentionText(backup({ retain_until: null, policy: {} }), now)).toBe("Protected indefinitely");
    expect(retentionText(backup({ state: "expired" }), now)).toMatch(/^Expired/);
    expect(backupTone("verified")).toBe("good");
    expect(backupTone("failed")).toBe("bad");
    expect(backupTone("expired")).toBe("warning");
  });

  it("lets only the right people delete, and protected backups only administrators", () => {
    expect(backupDeletion(backup({ protected: false }), user("quality.manage")).allowed).toBe(true);
    expect(backupDeletion(backup(), user("quality.manage"))).toEqual({ allowed: false, reason: expect.stringMatching(/administrator/) });
    expect(backupDeletion(backup(), user("quality.manage", "system.manage")).allowed).toBe(true);
    expect(backupDeletion(backup({ protected: false }), user("quality.use")).allowed).toBe(false);
    expect(backupDeletion(backup({ state: "restoring" }), user("quality.manage", "system.manage")).allowed).toBe(false);
    expect(backupDeletion(backup({ state: "deleted" }), user("quality.manage", "system.manage")).allowed).toBe(false);
  });

  it("restores only from a backup that passed its checks and can be reached", () => {
    expect(backupRestorable(backup())).toBe(true);
    expect(backupRestorable(backup({ state: "expired" }))).toBe(true);
    expect(backupRestorable(backup({ reachable: false }))).toBe(false);
    expect(backupRestorable(backup({ state: "failed", verify_ok: false }))).toBe(false);
    expect(backupRestorable(backup({ track_id: null }))).toBe(false);
    expect(backupRestorable(backup({ state: "restored" }))).toBe(false);
  });

  it("names where a backup is only to people who manage Quality or Storage", () => {
    expect(seesLocations(user("quality.use"))).toBe(false);
    expect(seesLocations(user("quality.use", "quality.manage"))).toBe(true);
    expect(seesLocations(user("storage.manage"))).toBe(true);
    expect(backupPlace(backup({ location_name: "Backup disk" }), user("quality.manage"))).toBe("On Backup disk");
    expect(backupPlace(backup({ location_name: null }), user("storage.manage"))).toBe("Its location was removed");
    expect(backupPlace(backup({ location_name: null }), user("quality.use"))).toBeNull();
  });

  it("says Sonara Vault holds a Vault-backed backup, and that deleting it leaves Vault's copy", () => {
    const held = backup({ vault_backed: true, location_name: "Offsite" });
    expect(backupPlace(held, user("quality.manage"))).toBe("Held by Sonara Vault on Offsite");
    expect(backupPlace(held, user("quality.use"))).toBe("Held by Sonara Vault");
    expect(backupDeletionText(held, "MP3 · 320 kbps")).toBe(
      "The backup of “Song” (MP3 · 320 kbps) is removed from Quality only: Sonara Vault on Offsite keeps its copy until Vault’s retention removes it. Quality can’t restore the file from this backup afterwards.",
    );
    expect(backupDeletionText(backup(), "")).toBe("The backup of “Song” is deleted from Backup disk. The file it holds can’t be restored afterwards.");
  });

  it("counts the states that matter", () => {
    expect(summaryCounts({ states: { verified: 3, deleted: 9, failed: 1 } })).toEqual([
      { state: "verified", count: 3 },
      { state: "failed", count: 1 },
    ]);
  });
});

describe("cleanup previews", () => {
  const ready = { state: "ready" as const, result: { backup_ids: ["b1", "b2"], count: 2, bytes: 100, kept: [{ backup_id: "b3", reasons: ["protected", "only_copy"] }, { backup_id: "b4", reasons: ["protected"] }], kept_count: 2, large: true, confirm_over: 1, filters: {} } };

  it("reads a ready plan and nothing else", () => {
    expect(cleanupPlanOf({ state: "running", result: {} })).toBeNull();
    expect(cleanupPlanOf({ state: "ready", result: {} })).toBeNull();
    const plan = cleanupPlanOf(ready);
    expect(plan?.count).toBe(2);
    expect(plan && keptByReason(plan)).toEqual([
      ["protected", 2],
      ["only_copy", 1],
    ]);
    expect(keepReasonLabel("only_copy")).toBe("It’s the recording’s only copy");
    expect(keepReasonLabel("something_new")).toBe("something new");
  });

  it("needs an administrator for a large cleanup", () => {
    const plan = cleanupPlanOf(ready);
    expect(plan).not.toBeNull();
    if (!plan) return;
    expect(cleanupConfirmation(plan, user("quality.manage"))).toEqual({ needsLarge: true, allowed: false });
    expect(cleanupConfirmation(plan, user("quality.manage", "system.manage"))).toEqual({ needsLarge: true, allowed: true });
    expect(cleanupConfirmation({ ...plan, large: false }, user("quality.manage"))).toEqual({ needsLarge: false, allowed: true });
    expect(cleanupConfirmation({ ...plan, large: false }, user("quality.use"))).toEqual({ needsLarge: false, allowed: false });
    expect(cleanupConfirmation({ ...plan, large: false, count: 0 }, user("quality.manage")).allowed).toBe(false);
  });
});

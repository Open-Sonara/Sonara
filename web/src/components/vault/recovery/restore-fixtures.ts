/**
 * Sonara Vault (Phase 40), W2: answers shaped like the server's Explorer, restore, restore test and recovery mode
 * routes, for the unit tests of those pages (not used by the app). Requests go through `binFake` from
 * `recycle-fixtures.ts`.
 */
import type { ContentsReady, ExplorerItem, ExplorerPoint, PointListItem } from "@/lib/vault/explorer";
import type { RecoveryMode, RestoreTest } from "@/lib/vault/recovery";
import type { PlanItem, PreviewReady, Restore } from "@/lib/vault/restores";
import { AT } from "./recycle-fixtures";

export const R_IDS = {
  me: "0193a2b4-0000-7000-8000-000000000001",
  point: "0193a2b4-0000-7000-8000-0000000000e1",
  point2: "0193a2b4-0000-7000-8000-0000000000e2",
  track: "0193a2b4-0000-7000-8000-0000000000f1",
  playlist: "0193a2b4-0000-7000-8000-0000000000f2",
  workflow: "0193a2b4-0000-7000-8000-0000000000f3",
  restore: "0193a2b4-0000-7000-8000-0000000000aa",
  job: "0193a2b4-0000-7000-8000-0000000000c1",
  test: "0193a2b4-0000-7000-8000-0000000000bb",
} as const;

export function explorerPoint(over: Partial<ExplorerPoint> = {}): ExplorerPoint {
  return { id: R_IDS.point, kind: "full", status: "complete", created_at: AT, completed_at: AT, categories: ["database", "media"], note: null, ...over };
}

export function pointListItem(over: Partial<PointListItem> = {}): PointListItem {
  return {
    id: R_IDS.point,
    kind: "full",
    status: "complete",
    policy_name: "Nightly",
    categories: ["database", "media"],
    pinned: false,
    legacy: false,
    verification: "uploaded",
    note: null,
    created_at: AT,
    completed_at: AT,
    ...over,
  };
}

export function contents(over: Partial<ContentsReady> = {}): ContentsReady {
  return {
    state: "ready",
    point: explorerPoint(),
    counts: { tracks: 1, albums: 0, artists: 0, playlists: 1, folders: 0, collections: 0, workflows: 0 },
    has_catalog: true,
    has_database: true,
    has_config: true,
    items: [],
    next_cursor: null,
    ...over,
  };
}

export function explorerItem(over: Partial<ExplorerItem> = {}): ExplorerItem {
  return { kind: "tracks", id: R_IDS.track, name: "Both Sides Now", owner_id: null, deleted: false, artists: ["Joni Mitchell"], album: "Clouds", duration_ms: 275_000, ...over };
}

export function planItem(over: Partial<PlanItem> = {}): PlanItem {
  return { key: `recording:${R_IDS.track}`, type: "recording", id: R_IDS.track, label: "Both Sides Now", status: "missing", action: "restore", rows: { tracks: 1, track_artists: 1 }, ...over };
}

export function previewReady(over: Partial<PreviewReady> = {}): PreviewReady {
  const items = over.items ?? [planItem()];
  return {
    state: "ready",
    point: { id: R_IDS.point, kind: "full", created_at: AT, status: "complete" },
    staging: { needed: true, available: true, database: "ready" },
    items,
    conflicts: items.filter((i) => i.status === "exists" || i.status === "matches").map((i) => i.key),
    needs_decisions: false,
    unsupported: items.filter((i) => i.status === "unsupported"),
    totals: { entities: items.length, restorable: items.filter((i) => i.action !== "none" && i.action !== "skip").length, rows: 2, media_files: 0, media_bytes: 0 },
    ...over,
  };
}

export function restore(over: Partial<Restore> = {}): Restore {
  return {
    id: R_IDS.restore,
    kind: "selective",
    state: "preview",
    point_id: R_IDS.point,
    source: "point",
    selection: { items: [{ type: "recording", id: R_IDS.track }], options: {} },
    conflict_policy: "missing_only",
    decisions: null,
    target: null,
    preview: previewReady(),
    results: null,
    estimate: { estimate: true, media_bytes: 0, database_bytes: 1_048_576, download_bytes: 1_048_576, cost: null, note: "Byte counts are estimates from the recovery point; transfer cost isn't estimated." },
    requested_by_id: R_IDS.me,
    job_id: R_IDS.job,
    job_status: "completed",
    job_step: null,
    created_at: AT,
    expires_at: "2026-12-01T11:00:00Z",
    started_at: null,
    finished_at: null,
    duration_s: null,
    ...over,
  };
}

export function restoreTest(over: Partial<RestoreTest> = {}): RestoreTest {
  return {
    id: R_IDS.test,
    point_id: R_IDS.point,
    policy_id: null,
    scope: "metadata",
    status: "passed",
    checks: { restore: { status: "passed", message: "Restored." }, foreign_keys: { status: "passed", message: "Every reference holds." } },
    media_sampled: 0,
    media_ok: 0,
    duration_s: 42,
    report: { duration_s: 42, throughput_bps: 2_097_152, bytes_restored: 88_080_384, database: { tables: 120, rows: 54_000 } },
    job_id: R_IDS.job,
    requested_by_id: R_IDS.me,
    created_at: AT,
    finished_at: AT,
    ...over,
  };
}

export function recoveryMode(over: Partial<RecoveryMode> = {}): RecoveryMode {
  return {
    active: true,
    point_id: R_IDS.point,
    restored_at: AT,
    approved_by_id: null,
    approved_at: null,
    steps: [
      { key: "database", label: "Database restored", status: "done", message: "The database was restored and migrated." },
      { key: "checks", label: "Relationships and permissions validated", status: "pending", message: "Not run yet: run the checks." },
      {
        key: "integrations",
        label: "Integrations to review",
        status: "info",
        message: "Review webhooks, modules and storage connections before approving: they reach outside this server once recovery mode ends.",
        counts: { event_webhooks: 2, held_deliveries: 5 },
      },
    ],
    ...over,
  };
}

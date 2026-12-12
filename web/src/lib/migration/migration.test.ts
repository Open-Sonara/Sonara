import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { availableParts, CATEGORY_OPTION_PARTS, categoryOptionsPart, JOB_PARTS, PLAN_PARTS, SOURCE_PARTS, UPLOAD_PARTS } from "@/components/migration/parts";
import type { MigrationPart } from "@/components/migration/parts/types";
import type { Permission } from "@/lib/api/types";
import { ENTITY_FIELD_TYPES } from "@/lib/flow/editor/fields";
import { notificationTarget } from "@/lib/notifications/notifications";
import { TEMPLATE_KINDS } from "@/lib/templates/templates";
import { DESTINATION_ROUTES } from "@/lib/workspace/workspace";
import { migrationApi, migrationKeys, migrationPickerApi, migrationPickerKeys } from "./api";
import { activeMigrationSection, BUILT_PAGES, canUseMigration, MIGRATION_SECTIONS, type MigrationPageKey, migrationSettingsAvailable, visibleMigrationSections } from "./nav";
import { migrationEventHandler, staleKeys } from "./realtime";
import { CATEGORY_LABELS, JOB_ACTIVE, JOB_STATE_LABELS, JOB_STATES, MIGRATION_CATEGORIES, MIGRATION_REALTIME_EVENTS, PERSONAL_CATEGORIES, SUPPORT_LABELS, SUPPORT_LEVELS } from "./types";

const calls: { method: string; path: string; body?: unknown; query?: unknown; form?: string[] }[] = [];
vi.mock("@/lib/api/client", () => {
  const read =
    (method: string) =>
    (path: string, options?: { query?: unknown }) => {
      calls.push({ method, path, ...(options?.query ? { query: options.query } : {}) });
      return Promise.resolve({});
    };
  const write =
    (method: string) =>
    (path: string, body?: unknown, options?: { query?: unknown }) => {
      calls.push({ method, path, ...(body !== undefined ? { body } : {}), ...(options?.query ? { query: options.query } : {}) });
      return Promise.resolve({});
    };
  return {
    api: { get: read("get"), delete: read("delete"), post: write("post"), put: write("put"), patch: write("patch") },
    apiRequest: (path: string, options: { method: string; formData: FormData }) => {
      calls.push({ method: options.method.toLowerCase(), path, form: [...options.formData.keys()] });
      return Promise.resolve({});
    },
  };
});

beforeEach(() => {
  calls.length = 0;
});

afterEach(() => {
  vi.useRealTimers();
});

const user = (...permissions: Permission[]) => ({ permissions });
const ID = "0193a2b4-0000-7000-8000-000000000001";
const FP = "a".repeat(64);

describe("migration client", () => {
  it("calls the documented endpoints", async () => {
    await migrationApi.providers();
    await migrationApi.uploads();
    await migrationApi.uploadFile(new Blob(["#EXTM3U"]), "mix.m3u");
    await migrationApi.createSource({ adapter: "files", upload_ids: [ID] });
    await migrationApi.sources({ everyone: true });
    await migrationApi.testSource(ID);
    await migrationApi.capabilities(ID, true);
    await migrationApi.disconnectSource(ID);
    await migrationApi.createPlan({ source_id: ID, categories: { playlists: { enabled: true } } });
    await migrationApi.archivePlan(ID);
    await migrationApi.createJob(ID);
    await migrationApi.jobs({ active: true, limit: 20 });
    await migrationApi.preview(ID);
    await migrationApi.approve(ID, { preview_fingerprint: FP });
    await migrationApi.pause(ID);
    await migrationApi.resume(ID);
    expect(calls).toEqual([
      { method: "get", path: "/migration/providers" },
      { method: "get", path: "/migration/uploads", query: { limit: 50 } },
      { method: "post", path: "/migration/uploads", form: ["file"] },
      { method: "post", path: "/migration/sources", body: { adapter: "files", upload_ids: [ID] } },
      { method: "get", path: "/migration/sources", query: { everyone: true } },
      { method: "post", path: `/migration/sources/${ID}/test` },
      { method: "get", path: `/migration/sources/${ID}/capabilities`, query: { refresh: true } },
      { method: "delete", path: `/migration/sources/${ID}` },
      { method: "post", path: "/migration/plans", body: { source_id: ID, categories: { playlists: { enabled: true } } } },
      { method: "delete", path: `/migration/plans/${ID}` },
      { method: "post", path: "/migration/jobs", body: { plan_id: ID, kind: "import" } },
      { method: "get", path: "/migration/jobs", query: { active: true, limit: 20 } },
      { method: "get", path: `/migration/jobs/${ID}/preview` },
      { method: "post", path: `/migration/jobs/${ID}/approve`, body: { preview_fingerprint: FP } },
      { method: "post", path: `/migration/jobs/${ID}/pause` },
      { method: "post", path: `/migration/jobs/${ID}/resume` },
    ]);
  });

  it("reads Flow's pickers from the person's own sources and jobs", async () => {
    await migrationPickerApi.sources();
    await migrationPickerApi.jobs();
    expect(calls).toEqual([
      { method: "get", path: "/migration/sources", query: { include_disconnected: false, limit: 200 } },
      { method: "get", path: "/migration/jobs", query: { limit: 100 } },
    ]);
    expect(migrationPickerKeys.sources[0]).toBe("migration");
    expect(migrationPickerKeys.jobs[0]).toBe("migration");
  });

  it("keeps every query under one root so a reconnect refreshes all of them", () => {
    const keys: (readonly unknown[])[] = [
      migrationKeys.overview,
      migrationKeys.providers,
      migrationKeys.uploads,
      migrationKeys.sources,
      migrationKeys.source(ID),
      migrationKeys.capabilities(ID),
      migrationKeys.plans,
      migrationKeys.plan(ID),
      migrationKeys.jobs,
      migrationKeys.job(ID),
      migrationKeys.preview(ID),
      migrationKeys.reviews,
      migrationKeys.exports,
    ];
    for (const key of keys) expect(key[0]).toBe(migrationKeys.all[0]);
  });
});

describe("migration vocabulary", () => {
  it("matches the server's categories, levels and job states", () => {
    expect(MIGRATION_CATEGORIES[0]).toBe("users");
    expect(MIGRATION_CATEGORIES).toHaveLength(23);
    expect(Object.keys(CATEGORY_LABELS).sort()).toEqual([...MIGRATION_CATEGORIES].sort());
    for (const category of PERSONAL_CATEGORIES) expect(MIGRATION_CATEGORIES).toContain(category);
    expect(Object.keys(SUPPORT_LABELS)).toEqual([...SUPPORT_LEVELS]);
    expect(Object.keys(JOB_STATE_LABELS).sort()).toEqual([...JOB_STATES].sort());
    for (const state of JOB_ACTIVE) expect(JOB_STATES).toContain(state);
    expect(MIGRATION_REALTIME_EVENTS.every((e) => e.startsWith("migration."))).toBe(true);
  });
});

describe("migration navigation", () => {
  const everything = new Set<MigrationPageKey>(MIGRATION_SECTIONS.map((s) => s.key));

  it("lists the spec's sections in order, each with one owner", () => {
    expect(MIGRATION_SECTIONS.map((s) => s.label)).toEqual([
      "Overview",
      "New migration",
      "Active jobs",
      "Saved configurations",
      "Connected sources",
      "Review queue",
      "Incremental synchronization",
      "Migration history",
      "Reports",
      "Exports",
      "Rollback",
      "Settings",
    ]);
    expect(new Set(MIGRATION_SECTIONS.map((s) => s.href)).size).toBe(MIGRATION_SECTIONS.length);
    expect(MIGRATION_SECTIONS.every((s) => s.href === "/migration" || s.href.startsWith("/migration/"))).toBe(true);
  });

  it("shows only built pages, to people with migration.use (settings needs migration.manage)", () => {
    expect(canUseMigration(user())).toBe(false);
    expect(visibleMigrationSections(user(), everything)).toEqual([]);
    const personal = visibleMigrationSections(user("migration.use"), everything).map((s) => s.key);
    expect(personal).not.toContain("settings");
    expect(personal).toHaveLength(MIGRATION_SECTIONS.length - 1);
    expect(visibleMigrationSections(user("migration.use", "migration.manage"), everything)).toHaveLength(MIGRATION_SECTIONS.length);
    expect(visibleMigrationSections(user("migration.use"), new Set<MigrationPageKey>(["jobs"])).map((s) => s.key)).toEqual(["jobs"]);
    // nothing unbuilt is listed: on this build only the pages in built/*.ts appear
    expect(visibleMigrationSections(user("migration.use", "migration.manage")).map((s) => s.key)).toEqual(MIGRATION_SECTIONS.filter((s) => BUILT_PAGES.has(s.key)).map((s) => s.key));
    expect(migrationSettingsAvailable(new Set<MigrationPageKey>())).toBe(false);
    expect(migrationSettingsAvailable(new Set<MigrationPageKey>(["settings"]))).toBe(true);
  });

  it("finds the active section by the longest matching path", () => {
    const sections = MIGRATION_SECTIONS;
    expect(activeMigrationSection("/migration", sections)).toBe("/migration");
    expect(activeMigrationSection("/migration/", sections)).toBe("/migration");
    expect(activeMigrationSection(`/migration/jobs/${ID}`, sections)).toBe("/migration/jobs");
    expect(activeMigrationSection("/migration/settings", sections)).toBe("/migration/settings");
    expect(activeMigrationSection("/migrationx", sections)).toBeNull();
    expect(activeMigrationSection("/migration", sections.filter((s) => s.key !== "overview"))).toBeNull();
  });
});

describe("migration real-time", () => {
  it("maps events to the queries they make stale", () => {
    expect(staleKeys({ type: "migration.job_updated", payload: { job_id: ID, state: "ready" } })).toEqual([migrationKeys.jobs, migrationKeys.overview, migrationKeys.job(ID), migrationKeys.preview(ID)]);
    expect(staleKeys({ type: "migration.progress", payload: { job_id: ID, state: "running" } })).toEqual([migrationKeys.job(ID)]);
    expect(staleKeys({ type: "migration.progress", payload: { job_id: ID, state: "completed" } })).toEqual([migrationKeys.job(ID), migrationKeys.jobs, migrationKeys.overview]);
    expect(staleKeys({ type: "migration.stage_updated", payload: { job_id: ID } })).toEqual([migrationKeys.job(ID)]);
    expect(staleKeys({ type: "migration.review_changed", payload: { job_id: null, count: 3 } })).toEqual([migrationKeys.reviews, migrationKeys.overview]);
    expect(staleKeys({ type: "migration.upload_ready", payload: { upload_id: ID } })).toEqual([migrationKeys.uploads]);
    expect(staleKeys({ type: "migration.source_updated", payload: { source_id: ID } })).toEqual([migrationKeys.sources, migrationKeys.source(ID)]);
    expect(staleKeys({ type: "migration.unknown", payload: {} })).toEqual([]);
  });

  it("batches refreshes and refetches everything on resync", () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    const handler = migrationEventHandler(client, 500);
    for (let i = 0; i < 5; i += 1) handler.handle({ type: "migration.stage_updated", payload: { job_id: ID } } as never);
    handler.handle({ type: "watch.progress", payload: {} } as never);
    expect(invalidate).not.toHaveBeenCalled();
    vi.advanceTimersByTime(500);
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: [...migrationKeys.job(ID)] });
    handler.resync();
    expect(invalidate).toHaveBeenLastCalledWith({ queryKey: migrationKeys.all });
    handler.handle({ type: "migration.upload_ready", payload: {} } as never);
    handler.stop();
    vi.advanceTimersByTime(1000);
    expect(invalidate).toHaveBeenCalledTimes(2);
  });
});

describe("migration composition and entry points", () => {
  it("leaves out every part that isn't built, and parts needing a permission the person lacks", () => {
    const all: MigrationPart<never>[] = [...SOURCE_PARTS, ...PLAN_PARTS, ...CATEGORY_OPTION_PARTS, ...JOB_PARTS, ...UPLOAD_PARTS] as MigrationPart<never>[];
    for (const part of all) expect(part.heading.length).toBeGreaterThan(0);
    // vault.use: Sonara Vault's comparison on the job page (Phase 40)
    const admin = user("migration.use", "migration.manage", "vault.use");
    const built = all.filter((p) => p.available);
    expect(availableParts(all, admin)).toEqual(built);
    const fake = { available: true, owner: "MA", heading: "Paths", permission: "migration.manage", Component: () => null } as MigrationPart<never>;
    expect(availableParts([fake], user("migration.use"))).toEqual([]);
    expect(availableParts([fake], admin)).toEqual([fake]);
    // each category has at most one options part
    const claimed = CATEGORY_OPTION_PARTS.flatMap((p) => p.categories);
    expect(new Set(claimed).size).toBe(claimed.length);
    expect(categoryOptionsPart("playlists", admin, [{ ...CATEGORY_OPTION_PARTS[0], available: false }])).toBeNull();
  });

  it("links notifications, the workspace destination, Flow pickers and the template kind", () => {
    expect(notificationTarget({ category: "migration", data: { job_id: ID } })).toBe(`/migration/jobs/${ID}`);
    expect(notificationTarget({ category: "migration", data: {} })).toBe("/migration");
    expect(DESTINATION_ROUTES.migration).toBe("/migration");
    expect(ENTITY_FIELD_TYPES.has("migration_source")).toBe(true);
    expect(ENTITY_FIELD_TYPES.has("migration_job")).toBe(true);
    expect(TEMPLATE_KINDS).toContain("migration_plan");
  });
});

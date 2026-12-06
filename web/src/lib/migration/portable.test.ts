import { beforeEach, describe, expect, it, vi } from "vitest";
import { Cutover, Report, Rollback, Sync, BundleUpload } from "@/components/migration/parts/portable";
import { BUILT as PORTABLE_BUILT } from "./built/portable";
import { BUILT_PAGES, visibleMigrationSections } from "./nav";
import {
  BUNDLE_SCOPE_CATEGORIES,
  canRollBackNow,
  cutoverTone,
  EXPORT_CATEGORY_LABELS,
  EXPORT_FORMATS,
  EXPORT_SCOPE_CATEGORIES,
  exportableCategories,
  exportDownloadUrl,
  exportRequest,
  formatHasPaths,
  hasActiveExports,
  isRollbackable,
  outcomeTone,
  portableApi,
  portableKeys,
  reportCsvUrl,
  rollbackSummary,
  syncSetting,
  uploadOnly,
} from "./portable";
import { migrationKeys } from "./api";
import type { PlanView } from "./types";

const calls: { method: string; path: string; body?: unknown; query?: unknown }[] = [];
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
    API_BASE: "/api/v1",
    api: { get: read("get"), delete: read("delete"), post: write("post"), put: write("put"), patch: write("patch") },
    apiRequest: () => Promise.resolve({}),
  };
});

beforeEach(() => {
  calls.length = 0;
});

const ID = "0193a2b4-0000-7000-8000-000000000001";
const user = (...permissions: string[]) => ({ permissions });

describe("portability client", () => {
  it("calls the documented endpoints", async () => {
    await portableApi.exports();
    await portableApi.exports(true, 20);
    await portableApi.export(ID);
    await portableApi.createExport({ scope: "personal", format: "xspf", categories: ["playlists"] });
    await portableApi.deleteExport(ID);
    await portableApi.createBundle({ scope: "server", categories: ["library", "media"], options: { media: true } });
    await portableApi.instance();
    await portableApi.bundleSummary(ID);
    await portableApi.rollbackPreview(ID);
    await portableApi.rollback(ID);
    await portableApi.report(ID);
    await portableApi.diagnostics(ID);
    await portableApi.cutover(ID);
    await portableApi.markCutOver(ID);
    await portableApi.syncNow(ID);
    await portableApi.setSync(ID, { mode: "scheduled", interval_hours: 12 });
    expect(calls).toEqual([
      { method: "get", path: "/migration/exports", query: { everyone: undefined, limit: 50 } },
      { method: "get", path: "/migration/exports", query: { everyone: true, limit: 20 } },
      { method: "get", path: `/migration/exports/${ID}` },
      { method: "post", path: "/migration/exports", body: { scope: "personal", format: "xspf", categories: ["playlists"] } },
      { method: "delete", path: `/migration/exports/${ID}` },
      { method: "post", path: "/migration/bundles", body: { scope: "server", categories: ["library", "media"], options: { media: true } } },
      { method: "get", path: "/migration/instance" },
      { method: "get", path: `/migration/uploads/${ID}/bundle` },
      { method: "post", path: `/migration/jobs/${ID}/rollback-preview` },
      { method: "post", path: `/migration/jobs/${ID}/rollback` },
      { method: "get", path: `/migration/jobs/${ID}/report` },
      { method: "get", path: `/migration/jobs/${ID}/diagnostics` },
      { method: "get", path: `/migration/plans/${ID}/cutover` },
      { method: "post", path: `/migration/plans/${ID}/cutover` },
      { method: "post", path: `/migration/plans/${ID}/sync` },
      { method: "put", path: `/migration/plans/${ID}/sync`, body: { mode: "scheduled", interval_hours: 12 } },
    ]);
  });

  it("builds download links under the API base", () => {
    expect(exportDownloadUrl(ID)).toBe(`/api/v1/migration/exports/${ID}/download`);
    expect(reportCsvUrl(ID)).toBe(`/api/v1/migration/jobs/${ID}/report.csv`);
  });

  it("keeps its query keys under the migration root, so real-time refreshes reach them", () => {
    const root = migrationKeys.all[0];
    for (const key of [portableKeys.exports(), portableKeys.exports(true), portableKeys.instance, portableKeys.bundle(ID), portableKeys.report(ID), portableKeys.rollbackPreview(ID), portableKeys.cutover(ID)]) {
      expect(key[0]).toBe(root);
    }
    expect(portableKeys.exports().slice(0, 2)).toEqual([...migrationKeys.exports]);
  });
});

describe("what an export can hold", () => {
  it("offers playlists only for playlist files", () => {
    expect(exportableCategories("personal", "m3u8")).toEqual(["playlists", "smart_playlists"]);
    expect(exportableCategories("personal", "xspf")).toEqual(["playlists", "smart_playlists"]);
    expect(exportableCategories("server", "m3u8")).toEqual([]);
  });

  it("offers everything a scope holds as JSON, and the tabular kinds as CSV", () => {
    expect(exportableCategories("personal", "json")).toEqual([...EXPORT_SCOPE_CATEGORIES.personal]);
    expect(exportableCategories("server", "json")).toEqual([...EXPORT_SCOPE_CATEGORIES.server]);
    expect(exportableCategories("personal", "csv")).not.toContain("collections");
    expect(exportableCategories("server", "csv")).toEqual(["library", "tags", "relationships"]);
  });

  it("puts automation in bundles only, and media, settings and the library in server bundles only", () => {
    expect(exportableCategories("personal", "bundle")).toContain("automation");
    expect(exportableCategories("personal", "json")).not.toContain("automation");
    for (const c of ["media", "settings", "library"] as const) {
      expect(BUNDLE_SCOPE_CATEGORIES.personal).not.toContain(c);
      expect(BUNDLE_SCOPE_CATEGORIES.server).toContain(c);
    }
  });

  it("labels every category it offers and every format", () => {
    for (const scope of ["personal", "server"] as const) {
      for (const f of EXPORT_FORMATS) {
        for (const c of exportableCategories(scope, f.value)) expect(EXPORT_CATEGORY_LABELS[c]).toBeTruthy();
      }
    }
    expect(EXPORT_FORMATS.map((f) => f.value).sort()).toEqual(["bundle", "csv", "json", "m3u8", "xspf"]);
  });

  it("asks where files are only for playlist files", () => {
    expect(formatHasPaths("m3u8")).toBe(true);
    expect(formatHasPaths("xspf")).toBe(true);
    expect(formatHasPaths("csv")).toBe(false);
    expect(formatHasPaths("json")).toBe(false);
    expect(formatHasPaths("bundle")).toBe(false);
  });
});

describe("export requests", () => {
  it("sends bundles to the bundle endpoint without a format", () => {
    expect(exportRequest({ scope: "personal", format: "bundle", categories: ["playlists"], options: { paths: "mapped", path_prefix: "/x" } })).toEqual({
      kind: "bundle",
      body: { scope: "personal", categories: ["playlists"] },
    });
  });

  it("includes media and chosen accounts only in server bundles", () => {
    expect(exportRequest({ scope: "server", format: "bundle", categories: ["library", "media"], options: { users: [ID] } })).toEqual({
      kind: "bundle",
      body: { scope: "server", categories: ["library", "media"], options: { users: [ID], media: true } },
    });
    expect(exportRequest({ scope: "server", format: "bundle", categories: ["library"], options: { users: [] } }).body).toEqual({ scope: "server", categories: ["library"] });
  });

  it("sends paths only when they aren't the default, with a trimmed folder", () => {
    expect(exportRequest({ scope: "personal", format: "m3u8", categories: ["playlists"], options: { paths: "relative" } }).body).toEqual({
      scope: "personal",
      format: "m3u8",
      categories: ["playlists"],
      options: undefined,
    });
    expect(exportRequest({ scope: "personal", format: "m3u8", categories: ["playlists"], options: { paths: "mapped", path_prefix: "  /mnt/music  " } }).body).toEqual({
      scope: "personal",
      format: "m3u8",
      categories: ["playlists"],
      options: { paths: "mapped", path_prefix: "/mnt/music" },
    });
    expect(exportRequest({ scope: "personal", format: "json", categories: ["playlists"], options: { paths: "absolute" } }).body).toMatchObject({ options: undefined });
  });

  it("knows when exports are still being written", () => {
    expect(hasActiveExports([{ state: "ready" }, { state: "failed" }])).toBe(false);
    expect(hasActiveExports([{ state: "ready" }, { state: "running" }])).toBe(true);
    expect(hasActiveExports([{ state: "queued" }])).toBe(true);
  });
});

describe("rollback, reports, cutover and sync helpers", () => {
  it("rolls back imports and syncs once they've stopped", () => {
    expect(isRollbackable({ kind: "import" })).toBe(true);
    expect(isRollbackable({ kind: "sync" })).toBe(true);
    expect(isRollbackable({ kind: "rollback" })).toBe(false);
    expect(isRollbackable({ kind: "export_bundle" })).toBe(false);
    expect(canRollBackNow({ kind: "import", state: "completed" })).toBe(true);
    expect(canRollBackNow({ kind: "import", state: "rolled_back" })).toBe(true);
    expect(canRollBackNow({ kind: "import", state: "running" })).toBe(false);
    expect(canRollBackNow({ kind: "import", state: "paused" })).toBe(false);
    expect(canRollBackNow({ kind: "export_bundle", state: "completed" })).toBe(false);
  });

  it("says in one sentence what a rollback would do", () => {
    const base = { removed: 1, restored: 2, kept_modified: 1, kept_referenced: 2, review: 0, events: { count: 0, removable: true } };
    expect(rollbackSummary(base)).toBe("1 item removed, 2 restored, 3 kept.");
    expect(rollbackSummary({ ...base, removed: 4, review: 1, events: { count: 5, removable: true } })).toBe("4 items removed, 2 restored, 3 kept, 1 for review, 5 imported plays removed.");
    expect(rollbackSummary({ ...base, events: { count: 5, removable: false } })).toContain("5 imported plays kept");
  });

  it("never shows a partial result as a success", () => {
    expect(outcomeTone("completed")).toBe("good");
    expect(outcomeTone("completed_with_errors")).toBe("warning");
    expect(outcomeTone("failed")).toBe("bad");
    expect(outcomeTone("in_progress")).toBe("neutral");
    expect(cutoverTone("ok")).toBe("good");
    expect(cutoverTone("attention")).toBe("warning");
    expect(cutoverTone("unknown")).toBe("neutral");
  });

  it("reads a plan's sync setting with safe defaults", () => {
    const plan = (sync: Record<string, unknown>) => ({ sync }) as Pick<PlanView, "sync">;
    expect(syncSetting(plan({}))).toEqual({ mode: "manual", interval_hours: 24 });
    expect(syncSetting(plan({ mode: "scheduled", interval_hours: 6 }))).toEqual({ mode: "scheduled", interval_hours: 6 });
    expect(syncSetting(plan({ mode: "scheduled", interval_hours: 9000 }))).toEqual({ mode: "scheduled", interval_hours: 24 });
    expect(syncSetting(plan({ mode: "two_way" }))).toEqual({ mode: "manual", interval_hours: 24 });
  });

  it("treats sources made of uploads as synchronized by hand", () => {
    expect(uploadOnly(null)).toBe(false);
    expect(uploadOnly({ base_url: null, upload_ids: [ID] })).toBe(true);
    expect(uploadOnly({ base_url: "https://music.example", upload_ids: [] })).toBe(false);
  });
});

describe("what MP has built", () => {
  it("offers every portability part", () => {
    for (const part of [BundleUpload, Rollback, Report, Cutover, Sync]) {
      expect(part.available).toBe(true);
      expect(part.owner).toBe("MP");
    }
  });

  it("lists the Exports page for anyone who can use the Migration center", () => {
    expect(PORTABLE_BUILT).toEqual(["exports"]);
    expect(BUILT_PAGES.has("exports")).toBe(true);
    expect(visibleMigrationSections(user("migration.use") as never).map((s) => s.key)).toContain("exports");
  });
});

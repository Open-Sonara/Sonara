import { describe, expect, it } from "vitest";
import type { DirectoryEntry, ModuleDirectory } from "@/lib/api/types";
import { categoriesOf, compatibilityText, directoryStatus, humanizeCategory, installDirectory, reviewBadge, safeLink, sourceBadge, supportedText, visibleEntries } from "./directory";

const dir = (over: Partial<ModuleDirectory>): ModuleDirectory => ({ kind: "official", configured: true, url: "https://x/registry.json", name: "Sonara modules", verified: true, signature_required: true, fetched_at: "2026-11-28T10:00:00Z", error: null, module_count: 2, skipped: [], ...over });
const entry = (over: Partial<DirectoryEntry>): DirectoryEntry =>
  ({ id: "a.b.c", name: "B", description: "", author: "", license: "MIT", official: false, directory: "community", categories: [], repository: null, documentation: null, homepage: null, security_review: null, releases: [], latest: "1.0.0", latest_compatible: "1.0.0", compatible: true, installed_version: null, installed_status: null, update_available: null, ...over }) as DirectoryEntry;

describe("directory badges", () => {
  it("marks Official only for verified official entries", () => {
    expect(sourceBadge({ official: true, directory: "official" })).toEqual({ label: "Official", tone: "good" });
    expect(sourceBadge({ official: false, directory: "official" })).toEqual({ label: "From the official directory (unverified)", tone: "warning" });
    expect(sourceBadge({ official: false, directory: "community" })).toEqual({ label: "Community", tone: "neutral" });
    expect(reviewBadge({ status: "reviewed", reviewed_at: null, reviewer: null, notes: null, report_url: null }).tone).toBe("good");
    expect(reviewBadge({ status: "flagged", reviewed_at: null, reviewer: null, notes: null, report_url: null }).tone).toBe("bad");
    expect(reviewBadge(null).label).toBe("Not reviewed");
  });

  it("humanizes categories and says why an entry can't run here", () => {
    expect(humanizeCategory("library_scanner")).toBe("Library scanner");
    expect(humanizeCategory("ui-extension")).toBe("Ui extension");
    expect(compatibilityText(entry({}))).toBeNull();
    expect(compatibilityText(entry({ compatible: false, releases: [{ problems: ["It needs Sonara 9.0.0 or newer; this server runs 1.0.0."] } as never] }))).toBe("Not compatible with this server: It needs Sonara 9.0.0 or newer; this server runs 1.0.0.");
    expect(compatibilityText(entry({ compatible: false }))).toBe("Not compatible with this server.");
    expect(supportedText({ sonara_api_version: "1", minimum_sonara_version: "1.0.0", maximum_sonara_version: null })).toBe("Sonara 1.0.0 and newer · module API 1");
    expect(safeLink("http://x")).toBeNull();
    expect(safeLink("https://github.com/x")).toBe("https://github.com/x");
  });
});

describe("directory status", () => {
  it("covers not set up, signed, unverified and a failed download", () => {
    expect(directoryStatus(dir({ configured: false }))).toMatchObject({ title: "Official directory", state: "Not set up (SONARA_OFFICIAL_MODULES_URL)" });
    expect(directoryStatus(dir({ kind: "community", configured: false })).state).toBe("Not set up (SONARA_COMMUNITY_MODULES_URL)");
    expect(directoryStatus(dir({})).state).toBe("Signed");
    expect(directoryStatus(dir({ verified: false })).state).toBe("Unverified: no signing key is configured, so its modules aren’t marked Official");
    expect(directoryStatus(dir({ kind: "community", verified: false })).state).toBe("Unverified: no signing key is configured");
    expect(directoryStatus(dir({ error: "The address answered HTTP 500." }), () => "28 Nov").warning).toBe("The address answered HTTP 500. Showing the copy from 28 Nov.");
    expect(directoryStatus(dir({ error: "Couldn’t download it.", module_count: 0 })).warning).toBe("Couldn’t download it.");
  });
});

describe("filtering and order", () => {
  it("lists official modules first and filters by text, category and source", () => {
    const list = [entry({ id: "z", name: "Zed", directory: "community", categories: ["theme"] }), entry({ id: "o", name: "Own", official: true, directory: "official", categories: ["library_scanner"] }), entry({ id: "a", name: "Alpha", directory: "community" })];
    expect(visibleEntries(list, { q: "", category: "", source: "all" }).map((e) => e.id)).toEqual(["o", "a", "z"]);
    expect(visibleEntries(list, { q: "zed", category: "", source: "all" }).map((e) => e.id)).toEqual(["z"]);
    expect(visibleEntries(list, { q: "", category: "theme", source: "all" }).map((e) => e.id)).toEqual(["z"]);
    expect(visibleEntries(list, { q: "", category: "", source: "official" }).map((e) => e.id)).toEqual(["o"]);
    expect(categoriesOf(list)).toEqual(["library_scanner", "theme"]);
  });
});

describe("installs", () => {
  it("name the entry's own directory, the Sonara registry included", () => {
    expect(installDirectory("registry")).toBe("registry");
    expect(installDirectory("official")).toBe("official");
    expect(installDirectory("community")).toBe("community");
    expect(installDirectory("elsewhere")).toBeUndefined();
  });
});

import { existsSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import type { Permission } from "@/lib/api/types";
import { activeInsightsPage, BUILT_PAGES, canOpenPage, canUseInsights, INSIGHTS_HOME, INSIGHTS_PAGES, type InsightsBuiltKey, insightsPageBuilt, visibleInsightsPages } from "./nav";

const ALL = new Set<InsightsBuiltKey>(INSIGHTS_PAGES.map((p) => p.key));
const who = (...permissions: Permission[]) => ({ permissions: ["library.stream" as Permission, ...permissions] });
const labels = (pages: { label: string }[]) => pages.map((p) => p.label);

describe("the Insights pages", () => {
  it("every page that is turned on has a page file, so nothing unbuilt is linked", () => {
    const app = join(process.cwd(), "src/app/(app)/insights");
    for (const page of INSIGHTS_PAGES.filter((p) => BUILT_PAGES.has(p.key))) {
      expect(existsSync(join(app, page.href.slice(INSIGHTS_HOME.length), "page.tsx")), page.href).toBe(true);
    }
  });

  it("every page has a switch of its own, and every switch a page or a part of one", () => {
    expect(ALL.size).toBe(INSIGHTS_PAGES.length);
    for (const key of BUILT_PAGES) expect(ALL.has(key) || key === "retention", key).toBe(true);
  });

  it("lists the pages in the order of the plan, and the server's by permission", () => {
    const listener = visibleInsightsPages(who(), ALL);
    expect(labels(listener.yours)).toEqual(["Overview", "Listening", "Tracks", "Artists", "Albums", "Genres", "Taste", "Discovery", "History", "Library", "Dashboards", "Reports", "Settings"]);
    expect(listener.server).toEqual([]);
    expect(labels(visibleInsightsPages(who("quality.use"), ALL).yours)).toContain("Quality");
    expect(labels(visibleInsightsPages(who("storage.manage"), ALL).server)).toEqual(["Storage", "Bandwidth", "Costs"]);
    expect(labels(visibleInsightsPages(who("acquisition.request", "flow.use", "system.view"), ALL).server)).toEqual(["Acquisition", "Automation", "Server"]);
  });

  it("shows nothing to people who can't play music, and no page before it's built", () => {
    expect(canUseInsights({ permissions: ["library.view"] })).toBe(false);
    expect(canUseInsights(null)).toBe(false);
    expect(visibleInsightsPages({ permissions: ["storage.manage"] }, ALL)).toEqual({ yours: [], server: [] });
    expect(labels(visibleInsightsPages(who(), new Set(["overview", "compare"])).yours)).toEqual(["Overview"]);
    expect(canOpenPage(who(), "storage", ALL)).toBe(false);
    expect(canOpenPage(who(), "compare", ALL)).toBe(true);
    expect(insightsPageBuilt("compare", new Set())).toBe(false);
  });

  it("finds the page a path belongs to", () => {
    expect(activeInsightsPage("/insights")?.key).toBe("overview");
    expect(activeInsightsPage("/insights/")?.key).toBe("overview");
    expect(activeInsightsPage("/insights/reports/4711")?.key).toBe("reports");
    expect(activeInsightsPage("/insights/shared")?.key).toBe("shared");
    expect(activeInsightsPage("/insights/nothing")).toBeNull();
  });
});

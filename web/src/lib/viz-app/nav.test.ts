import { existsSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import type { Permission } from "@/lib/api/types";
import { activeVizPage, BUILT_PARTS, canOpenVizPage, canUseVisualizer, presetHref, readPresetRef, visibleVizPages, VIZ_HOME, VIZ_PAGES, type VizBuiltKey, vizBuilt } from "./nav";

const ALL = new Set<VizBuiltKey>(VIZ_PAGES.map((p) => p.key));
const who = (...permissions: Permission[]) => ({ permissions: ["library.stream" as Permission, ...permissions] });
const labels = (pages: { label: string }[]) => pages.map((p) => p.label);

describe("the Visualizer's pages", () => {
  it("every page that is turned on has a page file, so nothing unbuilt is linked", () => {
    const app = join(process.cwd(), "src/app/(app)/visualizer");
    for (const page of VIZ_PAGES.filter((p) => BUILT_PARTS.has(p.key))) {
      const file = page.key === "editor" ? "edit/[ref]/page.tsx" : join(page.href.slice(VIZ_HOME.length), "page.tsx");
      expect(existsSync(join(app, file)), page.href).toBe(true);
    }
  });

  it("every switch is a page's or a part's without one", () => {
    expect(ALL.size).toBe(VIZ_PAGES.length);
    for (const key of BUILT_PARTS) expect(ALL.has(key) || key === "player" || key === "capture", key).toBe(true);
  });

  it("lists the pages in the order of the plan, by permission, and lights only where there are any", () => {
    expect(labels(visibleVizPages(who(), null, ALL))).toEqual(["Presets", "Collections", "Timelines", "Settings"]);
    expect(labels(visibleVizPages(who("visualizer.use"), { lights: false, can_manage: false }, ALL))).toEqual(["Presets", "Collections", "Rules", "Timelines", "Displays and overlays", "Settings"]);
    expect(labels(visibleVizPages(who(), { lights: true, can_manage: false }, ALL))).toContain("Lights");
    expect(labels(visibleVizPages(who("system.manage"), { lights: false, can_manage: true }, ALL))).toContain("Lights");
  });

  it("shows nothing to people who can't play music, and no page before it's built", () => {
    expect(canUseVisualizer({ permissions: ["library.view"] })).toBe(false);
    expect(canUseVisualizer(null)).toBe(false);
    expect(visibleVizPages({ permissions: ["visualizer.use"] }, null, ALL)).toEqual([]);
    expect(labels(visibleVizPages(who("visualizer.use"), null, new Set(["presets", "editor"])))).toEqual(["Presets"]);
    expect(canOpenVizPage(who("visualizer.use"), "editor", null, ALL)).toBe(true);
    expect(canOpenVizPage(who(), "editor", null, ALL)).toBe(false);
    expect(vizBuilt("rules", new Set())).toBe(false);
  });

  it("finds the page a path belongs to", () => {
    expect(activeVizPage("/visualizer")?.key).toBe("presets");
    expect(activeVizPage("/visualizer/")?.key).toBe("presets");
    expect(activeVizPage("/visualizer/timelines/4711")?.key).toBe("timelines");
    expect(activeVizPage("/visualizer/edit/builtin%3Aaurora")?.key).toBe("editor");
    expect(activeVizPage("/visualizer/nothing")).toBeNull();
  });

  it("reads references like the server, and links to them", () => {
    const ref = "preset:0f0e0d0c-0b0a-4908-8706-050403020100";
    expect(readPresetRef("builtin:aurora")).toBe("builtin:aurora");
    expect(readPresetRef(ref)).toBe(ref);
    for (const bad of [null, "", "aurora", "builtin:", "builtin:../x", "preset:1", `${ref} `, "javascript:alert(1)"]) expect(readPresetRef(bad)).toBeNull();
    expect(presetHref("builtin:aurora")).toBe("/visualizer?preset=builtin%3Aaurora");
  });
});

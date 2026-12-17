import { existsSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { blendDetail } from "./fixtures";
import {
  activeBlendHref,
  BLEND_SECTIONS,
  BLEND_TABS,
  type BlendPageKey,
  BLENDS_HOME,
  blendHref,
  BUILT_PAGES,
  visibleBlendSections,
  visibleBlendTabs,
} from "./nav";

const ALL = new Set<BlendPageKey>([...BLEND_SECTIONS, ...BLEND_TABS].map((p) => p.key));
const listener = { permissions: ["library.stream"] };
const keys = (pages: { key: BlendPageKey }[]) => pages.map((p) => p.key);

describe("the Blend pages", () => {
  it("every page that is turned on has a page file, so nothing unbuilt is linked", () => {
    const app = join(process.cwd(), "src/app/(app)/blends");
    for (const page of BLEND_SECTIONS.filter((s) => BUILT_PAGES.has(s.key))) {
      const path = page.href.slice(BLENDS_HOME.length);
      expect(existsSync(join(app, "(center)", path, "page.tsx")), page.href).toBe(true);
    }
    for (const tab of BLEND_TABS.filter((t) => BUILT_PAGES.has(t.key))) {
      expect(existsSync(join(app, "[id]", tab.path, "page.tsx")), tab.path || "overview").toBe(true);
    }
  });

  it("every page has a switch of its own", () => {
    expect(ALL.size).toBe(BLEND_SECTIONS.length + BLEND_TABS.length);
  });

  it("the center lists what works, for people who can listen", () => {
    expect(keys(visibleBlendSections(listener, new Set(["blends"])))).toEqual(["blends"]);
    expect(keys(visibleBlendSections(listener, ALL))).toEqual(["blends", "invitations", "taste", "settings"]);
    expect(visibleBlendSections({ permissions: ["library.view"] }, ALL)).toEqual([]);
    expect(visibleBlendSections(null, ALL)).toEqual([]);
  });

  it("a Blend has the tabs with something to show for the person asking", () => {
    expect(keys(visibleBlendTabs(blendDetail(), new Set(["overview", "participants"])))).toEqual(["overview", "participants"]);
    const all = keys(visibleBlendTabs(blendDetail({ has_playlist: true }), ALL));
    expect(all).toEqual(["overview", "playlist", "participants", "compatibility", "discoveries", "votes", "history", "challenges", "collections", "blendSettings", "privacy"]);
    // before the first playlist, alone
    const alone = keys(visibleBlendTabs(blendDetail({ participants: 1 }), ALL));
    for (const key of ["compatibility", "discoveries", "history", "challenges"]) expect(alone).not.toContain(key);
    // a viewer shares nothing and changes nothing
    const viewer = blendDetail({ role: "viewer" });
    viewer.access = { ...viewer.access, configure: false, delete: false, suggest: false, approve: false };
    viewer.settings = { ...viewer.settings, voting: { ...viewer.settings.voting, enabled: false } };
    const shown = keys(visibleBlendTabs(viewer, ALL));
    for (const key of ["blendSettings", "privacy", "votes"]) expect(shown).not.toContain(key);
  });

  it("marks the page a path belongs to", () => {
    const home = blendHref("b1");
    const tabs = [home, blendHref("b1", "/playlist"), blendHref("b1", "/participants")];
    expect(activeBlendHref("/blends/b1", tabs, home)).toBe(home);
    expect(activeBlendHref("/blends/b1/", tabs, home)).toBe(home);
    expect(activeBlendHref("/blends/b1/playlist", tabs, home)).toBe(tabs[1]);
    expect(activeBlendHref("/blends/b1/participants/x", tabs, home)).toBe(tabs[2]);
    expect(activeBlendHref("/blends/b1/playlists", tabs, home)).toBeNull();
    expect(activeBlendHref("/blends/new", [BLENDS_HOME, "/blends/settings"], BLENDS_HOME)).toBeNull();
  });
});

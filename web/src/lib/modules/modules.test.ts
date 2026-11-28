import { describe, expect, it } from "vitest";
import type { ConfigFieldSpec, ModuleExtensions, ModulePermission } from "@/lib/api/types";
import {
  blockTrackIds,
  configBody,
  configControls,
  configDraft,
  enableState,
  findTheme,
  groupEvents,
  knownBlocks,
  linkTarget,
  moduleKeyHref,
  parseThemeKey,
  SECRET_MASK,
  themeVariables,
} from "./modules";

describe("module blocks", () => {
  it("keeps the known block types and skips the rest", () => {
    const blocks = knownBlocks([{ type: "heading", text: "Hi" }, { type: "html", html: "<b>no</b>" }, null, "x", { type: "divider" }]);
    expect(blocks.map((b) => b.type)).toEqual(["heading", "divider"]);
    expect(knownBlocks("nope")).toEqual([]);
  });

  it("tells https links from Sonara paths and refuses everything else", () => {
    expect(linkTarget("https://example.org/docs")).toEqual({ kind: "external", href: "https://example.org/docs" });
    expect(linkTarget("/manage?tab=x")).toEqual({ kind: "internal", href: "/manage?tab=x" });
    expect(linkTarget("http://example.org")).toBeNull();
    expect(linkTarget("javascript:alert(1)")).toBeNull();
    expect(linkTarget("//evil.example")).toBeNull();
    expect(linkTarget(null)).toBeNull();
  });

  it("collects the track ids a page needs", () => {
    expect(
      blockTrackIds([
        { type: "tracks", track_ids: ["a", "b"] },
        { type: "list", items: [{ title: "x", track_id: "c" }, { title: "y" }, { title: "z", track_id: "a" }] },
      ]),
    ).toEqual(["a", "b", "c"]);
  });

  it("routes module sidebar destinations", () => {
    expect(moduleKeyHref("module:community.example.scanner:scanner")).toBe("/modules/community.example.scanner/scanner");
    expect(moduleKeyHref("page:rewind")).toBeNull();
  });
});

describe("the permission review", () => {
  const perm = (id: string, status: string): ModulePermission => ({ id, description: "", status, decided_at: null });
  it("keeps Enable off until every permission is decided", () => {
    expect(enableState({ status: "registered", problems: [], permissions: [perm("library:read", "granted"), perm("events:subscribe", "requested")] })).toEqual({
      can: false,
      reason: "Grant or deny every requested permission first (1 left).",
    });
    expect(enableState({ status: "registered", problems: [], permissions: [perm("library:read", "granted"), perm("events:subscribe", "denied")] }).can).toBe(true);
    expect(enableState({ status: "incompatible", problems: ["Needs Sonara 9.0.0."], permissions: [] })).toEqual({ can: false, reason: "Needs Sonara 9.0.0." });
    expect(enableState({ status: "enabled", problems: [], permissions: [] }).can).toBe(false);
  });
});

describe("the settings form", () => {
  const schema: Record<string, ConfigFieldSpec> = {
    folder: { type: "string", title: "Folder", required: true },
    token: { type: "string", title: "Token", secret: true },
    depth: { type: "integer", title: "Depth", minimum: 1, maximum: 5, default: 2 },
    ratio: { type: "number", title: "Ratio" },
    mode: { type: "string", title: "Mode", enum: ["fast", "full"] },
    level: { type: "integer", title: "Level", enum: [1, 2] },
    on: { type: "boolean", title: "On" },
  };

  it("builds a control per type", () => {
    expect(configControls(schema).map((c) => [c.key, c.kind])).toEqual([
      ["folder", "text"],
      ["token", "password"],
      ["depth", "integer"],
      ["ratio", "number"],
      ["mode", "select"],
      ["level", "select"],
      ["on", "boolean"],
    ]);
    expect(configControls(schema)[2]).toMatchObject({ min: 1, max: 5, required: false });
    expect(configControls(schema)[0].required).toBe(true);
  });

  it("starts from the stored values, defaults and the secret mask", () => {
    expect(configDraft(schema, { folder: "/nas", token: SECRET_MASK })).toEqual({ folder: "/nas", token: SECRET_MASK, depth: "2", ratio: "", mode: "", level: "", on: false });
  });

  it("checks required, numbers, ranges and choices, and types the values", () => {
    const bad = configBody(schema, { folder: " ", token: "", depth: "9", ratio: "x", mode: "slow", level: "2", on: true });
    expect(bad.errors).toEqual({ folder: "Required.", depth: "At most 5.", ratio: "Use a number.", mode: "Choose one of fast, full." });
    const good = configBody(schema, { folder: "/nas", token: SECRET_MASK, depth: "3", ratio: "0.5", mode: "full", level: "2", on: false });
    expect(good.errors).toEqual({});
    expect(good.values).toEqual({ folder: "/nas", token: SECRET_MASK, depth: 3, ratio: 0.5, mode: "full", level: 2, on: false });
    expect(configBody(schema, { ...good.values, depth: "2.5" } as never).errors.depth).toBe("Use a whole number.");
  });
});

describe("module themes", () => {
  const ext = (themes: ModuleExtensions["themes"]): ModuleExtensions =>
    ({ module: { id: "community.x.theme", name: "X", version: "1.0.0", health: "healthy" }, themes }) as unknown as ModuleExtensions;

  it("maps colors to CSS variables and ignores the rest", () => {
    const vars = themeVariables({ background: "#101010", accent: "#FF0000", text: "red", nope: "#000000" });
    expect(vars["--background"]).toBe("#101010");
    expect(vars["--sidebar"]).toBe("#101010");
    expect(vars["--brand"]).toBe("#ff0000");
    expect(themeVariables({ focus: "#00FF00" })["--ring"]).toBe("#00ff00");
    expect(vars["--foreground"]).toBeUndefined();
    expect(Object.keys(vars)).not.toContain("nope");
  });

  it("finds the chosen theme and falls back when the module is gone", () => {
    expect(parseThemeKey("community.x.theme:night")).toEqual({ moduleId: "community.x.theme", themeId: "night" });
    expect(parseThemeKey("nope")).toBeNull();
    const all = [ext([{ id: "night", name: "Night", mode: "dark", colors: { background: "#000000" } }])];
    expect(findTheme(all, "community.x.theme:night")?.theme.name).toBe("Night");
    expect(findTheme(all, "community.x.theme:day")).toBeNull();
    expect(findTheme([], "community.x.theme:night")).toBeNull();
    expect(findTheme(all, null)).toBeNull();
  });
});

describe("event types", () => {
  it("groups your activity apart from library and system events", () => {
    expect(
      groupEvents([
        { type: "track.discovered", scope: "system" },
        { type: "playback.started", scope: "user" },
        { type: "user.created", scope: "system" },
        { type: "rewind.generated", scope: "user" },
      ]),
    ).toEqual({ user: ["playback.started", "rewind.generated"], system: ["track.discovered", "user.created"] });
  });
});

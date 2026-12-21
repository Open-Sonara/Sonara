import { describe, expect, it } from "vitest";
import { vizServerSettings } from "./fixtures";
import { offeredGroups, SERVER_GROUPS, serverProblems } from "./settings";

const keys = (groups: { settings: readonly { key: string }[] }[]) => groups.flatMap((g) => g.settings.map((s) => s.key));

describe("the server's settings", () => {
  it("have words for every field, once", () => {
    expect([...keys([...SERVER_GROUPS]), "enabled"].sort()).toEqual(Object.keys(vizServerSettings()).sort());
  });

  it("leave out what isn't built, and groups with nothing in them", () => {
    expect(keys(offeredGroups(() => false))).toEqual(["max_presets"]);
    expect(offeredGroups((key) => key === "lights").map((g) => g.id)).toEqual(["limits", "lights"]);
    expect(keys(offeredGroups(() => true))).toEqual(keys([...SERVER_GROUPS]));
  });

  it("are checked like on the server", () => {
    expect(serverProblems(vizServerSettings())).toEqual({});
    expect(serverProblems(vizServerSettings({ max_images: 0, max_hz: 1 }))).toEqual({});
    const problems = serverProblems(vizServerSettings({ max_presets: 0, max_hz: 31, stored_analysis_cache_mb: Number.NaN }));
    expect(Object.keys(problems).sort()).toEqual(["max_hz", "max_presets", "stored_analysis_cache_mb"]);
    expect(problems.max_presets).toBe("Enter a whole number from 1 to 10,000.");
  });
});

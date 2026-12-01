import { describe, expect, it } from "vitest";
import { groupVersions, versionGroup } from "./version-groups";

describe("other versions in groups", () => {
  it("puts each recording in the first group its types name", () => {
    expect(versionGroup({ relation: "original", types: [] })).toBe("originals");
    expect(versionGroup({ relation: "version", types: ["remastered"] })).toBe("originals");
    expect(versionGroup({ relation: "version", types: ["cover", "acoustic"] })).toBe("covers");
    expect(versionGroup({ relation: "version", types: ["nightcore"] })).toBe("speed");
    expect(versionGroup({ relation: "version", types: ["slowed_reverb"] })).toBe("speed");
    expect(versionGroup({ relation: "version", types: ["music_box"] })).toBe("instrumental");
    expect(versionGroup({ relation: "version", types: ["live"] })).toBe("live");
    expect(versionGroup({ relation: "version", types: ["demo"] })).toBe("other");
  });

  it("files types from modules by their category", () => {
    const catalog = [
      { slug: "chillstep", category: "derivative" },
      { slug: "harp", category: "arrangement" },
    ];
    expect(versionGroup({ relation: "version", types: ["chillstep"] }, catalog)).toBe("remixes");
    expect(versionGroup({ relation: "version", types: ["harp"] }, catalog)).toBe("instrumental");
  });

  it("lists only groups with recordings, in order, keeping the input order inside", () => {
    const groups = groupVersions([
      { id: 1, relation: "version", types: ["live"] },
      { id: 2, relation: "original", types: [] },
      { id: 3, relation: "version", types: ["nightcore"] },
      { id: 4, relation: "version", types: ["live", "acoustic"] },
    ]);
    expect(groups.map((g) => [g.key, g.items.map((i) => i.id)])).toEqual([
      ["originals", [2]],
      ["speed", [3]],
      ["acoustic", [4]],
      ["live", [1]],
    ]);
  });
});

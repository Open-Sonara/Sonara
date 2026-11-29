import { describe, expect, it } from "vitest";
import { afterMatchChoices, validAfterMatch } from "./after-match";

describe("after-match choices", () => {
  it("offers matching, looking and downloading", () => {
    const choices = afterMatchChoices({ canDownload: true, demoReason: null });
    expect(choices.map((c) => c.value)).toEqual(["match", "find", "download"]);
    expect(choices.every((c) => c.unavailable === null)).toBe(true);
  });

  it("explains why downloading isn't possible without the permission", () => {
    const download = afterMatchChoices({ canDownload: false, demoReason: null }).find((c) => c.value === "download")!;
    expect(download.unavailable).toMatch(/permission/);
  });

  it("keeps guests of a demo to matching only", () => {
    const choices = afterMatchChoices({ canDownload: true, demoReason: "Not in the demo." });
    expect(choices.filter((c) => c.unavailable).map((c) => c.value)).toEqual(["find", "download"]);
  });

  it("has nothing to look for on a YouTube playlist", () => {
    const choices = afterMatchChoices({ canDownload: true, demoReason: null, youtube: true });
    expect(choices.map((c) => c.value)).toEqual(["match", "download"]);
    expect(validAfterMatch("find", choices)).toBe("match");
    expect(validAfterMatch("download", choices)).toBe("download");
  });
});

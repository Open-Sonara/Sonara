import { describe, expect, it } from "vitest";
import { conflictText, formatAnalysisValue, moduleAnalysisRows } from "./analysis";
import { networkLabel, secretProblem } from "./modules";

describe("analysis results from modules", () => {
  it("formats each value with its unit", () => {
    expect(formatAnalysisValue("bpm", 127.96)).toBe("128 BPM");
    expect(formatAnalysisValue("energy", 0.814)).toBe("81%");
    expect(formatAnalysisValue("loudness_lufs", -9.04)).toBe("-9.0 LUFS");
    expect(formatAnalysisValue("key", "F#", "minor")).toBe("F# minor");
    expect(formatAnalysisValue("energy", undefined)).toBe("—");
  });

  it("lists what the module stored, key and mode together", () => {
    const rows = moduleAnalysisRows({ bpm: 120, key: "A", mode: "minor", energy: 0.5, labels: ["Anime"] });
    expect(rows.map((r) => [r.label, r.value])).toEqual([
      ["Tempo", "120 BPM"],
      ["Key", "A minor"],
      ["Energy", "50%"],
    ]);
    expect(moduleAnalysisRows({ mode: "major" })).toEqual([{ field: "mode", label: "Mode", value: "major" }]);
  });

  it("explains a disagreement with Sonara's own analysis", () => {
    expect(conflictText({ field: "bpm", module: 128, sonara: 120 })).toBe("Tempo: Sonara measured 120 BPM, this module says 128 BPM. Sonara’s value is used.");
  });
});

describe("module secrets and network", () => {
  it("checks a module secret like the server", () => {
    expect(secretProblem("")).toBeNull();
    expect(secretProblem("short")).toMatch(/32 characters/);
    expect(secretProblem("a".repeat(32))).toBeNull();
    expect(secretProblem(`${"a".repeat(32)} b`)).toMatch(/letters, digits/);
    expect(secretProblem("x".repeat(201))).toMatch(/200/);
  });

  it("says what the manifest says about network access", () => {
    expect(networkLabel({ required: true })).toBe("Needs network access");
    expect(networkLabel({ required: false })).toBe("Says it doesn’t need network access");
    expect(networkLabel({ required: false }, "static")).toMatch(/No service/);
    expect(networkLabel(undefined)).toBeNull();
  });
});

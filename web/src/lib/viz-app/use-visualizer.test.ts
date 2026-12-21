import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { newerVersion, presetPath, retryViz, vizOff } from "./api";
import { vizPreset, vizSettingsAnswer } from "./fixtures";
import { vizIsOn, withPreset } from "./use-visualizer";

const refusal = (status: number, code: string, details: Record<string, unknown> = {}) => new ApiError({ status, code, message: "No.", details });

describe("asking the server", () => {
  it("knows who turned it off, and a newer version from other conflicts", () => {
    expect(vizOff(refusal(409, "visualizer_disabled", { reason: "person" }))).toBe("person");
    expect(vizOff(refusal(409, "visualizer_disabled", { reason: "server" }))).toBe("server");
    expect(vizOff(refusal(404, "not_found"))).toBeNull();
    expect(newerVersion(refusal(409, "conflict", { reason: "version", current_version: 4 }))).toBe(4);
    expect(newerVersion(refusal(409, "conflict", { reason: "not_yours" }))).toBeNull();
  });

  it("asks again after a failure, never after a refusal", () => {
    expect(retryViz(0, refusal(503, "unavailable"))).toBe(true);
    expect(retryViz(0, refusal(409, "visualizer_disabled"))).toBe(false);
    expect(retryViz(2, new Error("network"))).toBe(false);
  });

  it("puts a reference into an address as one part", () => {
    expect(presetPath("builtin:aurora")).toBe("/visualizer/presets/builtin%3Aaurora");
  });

  it("is on when both the server and the person have it on", () => {
    expect(vizIsOn(undefined)).toBeUndefined();
    expect(vizIsOn(vizSettingsAnswer())).toBe(true);
    expect(vizIsOn(vizSettingsAnswer({ enabled: false }))).toBe(false);
    expect(vizIsOn(vizSettingsAnswer({}, false))).toBe(false);
  });
});

describe("a preset that changed", () => {
  const before = vizPreset();
  const other = vizPreset({ ref: "builtin:minimal", name: "Minimal" });
  const after = vizPreset({ marks: { ...before.marks, favorite: true } });

  it("is replaced wherever it's kept, and nothing else is", () => {
    const pages = { pages: [{ items: [before, other], next_cursor: "x" }, { items: [], next_cursor: null }], pageParams: [undefined, "x"] };
    expect(withPreset(pages, after)).toEqual({ ...pages, pages: [{ items: [after, other], next_cursor: "x" }, { items: [], next_cursor: null }] });
    const without = { items: [other], next_cursor: null };
    expect(withPreset(without, after)).toBe(without);
    expect(withPreset(undefined, after)).toBeUndefined();
  });

  it("keeps the document of one that was opened: an answer to a mark has none", () => {
    const opened = { ...before, document: { format: "sonara.visualizer.preset" }, changed: [] };
    expect(withPreset(opened, after)).toEqual({ ...opened, marks: after.marks });
    expect(withPreset(opened, other)).toBe(opened);
  });
});

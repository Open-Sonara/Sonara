import { describe, expect, it } from "vitest";
import { SHORTCUTS, formatKeys, matchShortcut } from "./shortcuts";

const press = (key: string, mods: Partial<{ ctrl: boolean; meta: boolean; shift: boolean; alt: boolean; code: string }> = {}) =>
  matchShortcut({ key, code: mods.code, ctrlKey: Boolean(mods.ctrl), metaKey: Boolean(mods.meta), shiftKey: Boolean(mods.shift), altKey: Boolean(mods.alt) });

describe("matchShortcut", () => {
  it("maps the editing shortcuts", () => {
    expect(press("z", { ctrl: true })).toBe("undo");
    expect(press("Z", { meta: true, shift: true })).toBe("redo");
    expect(press("y", { ctrl: true })).toBe("redo");
    expect(press("d", { ctrl: true })).toBe("duplicate");
    expect(press("a", { meta: true })).toBe("selectAll");
    expect(press("g", { ctrl: true })).toBe("group");
    expect(press("G", { ctrl: true, shift: true })).toBe("ungroup");
    expect(press("Delete")).toBe("delete");
    expect(press("Backspace")).toBe("delete");
  });

  it("maps view shortcuts", () => {
    expect(press("!", { shift: true, code: "Digit1" })).toBe("fitView");
    expect(press("F", { shift: true })).toBe("fullscreen");
    expect(press("k", { ctrl: true })).toBe("search");
    expect(press("/")).toBe("search");
    expect(press("?", { shift: true })).toBe("help");
    expect(press("Escape")).toBe("escape");
  });

  it("leaves other keys (and clipboard keys) alone", () => {
    expect(press("c", { ctrl: true })).toBeNull();
    expect(press("v", { ctrl: true })).toBeNull();
    expect(press("f")).toBeNull();
    expect(press("z", { ctrl: true, alt: true })).toBeNull();
    expect(press(" ")).toBeNull();
  });

  it("lists every shortcut once and formats keys per platform", () => {
    expect(new Set(SHORTCUTS.map((s) => s.id)).size).toBe(SHORTCUTS.length);
    expect(formatKeys("Mod+Shift+Z", false)).toBe("Ctrl+Shift+Z");
    expect(formatKeys("Mod+Shift+Z", true)).toBe("⌘⇧Z");
  });
});

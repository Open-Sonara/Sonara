import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Doc } from "@/lib/viz-app/editor/edit";
import { useEditorState } from "./use-editor";

const blank = { format: "sonara.visualizer.preset", version: 1, meta: { name: "New preset" } } as unknown as Doc;
const renamed = (doc: Doc): Doc => ({ ...doc, meta: { ...doc.meta, name: "Mine" } }) as Doc;

describe("what counts as an unsaved change", () => {
  it("a new preset nobody changed has none, so leaving it asks nothing; a change has one", () => {
    const { result } = renderHook(() => useEditorState({ key: "new", doc: blank, saved: null, version: 0, base: blank }, "u1"));
    expect(result.current.dirty).toBe(false);
    act(() => result.current.change(renamed));
    expect(result.current.dirty).toBe(true);
  });

  it("a new preset whose draft came back has its changes", () => {
    const { result } = renderHook(() => useEditorState({ key: "new", doc: renamed(blank), saved: null, version: 0, base: blank }, "u1"));
    expect(result.current.dirty).toBe(true);
  });

  it("a saved preset compares with what the server has", () => {
    const { result } = renderHook(() => useEditorState({ key: "preset:1", doc: blank, saved: blank, version: 3, base: blank }, "u1"));
    expect(result.current.dirty).toBe(false);
    act(() => result.current.change(renamed));
    expect(result.current.dirty).toBe(true);
  });
});

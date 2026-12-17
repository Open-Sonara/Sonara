import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { blendDetail } from "@/lib/blend/fixtures";
import { BlendSlots, SLOT_FILES, slotEntries, visibleSlots } from "./slots";
import type { BlendSlot, BlendSlotFile } from "./types";

vi.mock("@/lib/blend/use-blends", async (original) => ({
  ...(await original<typeof import("@/lib/blend/use-blends")>()),
  useBlendOptions: () => ({ data: undefined }),
}));

const say = (text: string) =>
  function Said() {
    return <p>{text}</p>;
  };

function Broken(): never {
  throw new Error("this panel is broken");
}

const file = (OVERVIEW: BlendSlot[], SETTINGS: BlendSlot[] = [], MINE: BlendSlot[] = []): BlendSlotFile => ({ OVERVIEW, SETTINGS, MINE });

afterEach(() => vi.restoreAllMocks());

describe("Blend slots", () => {
  it("puts the three builders' entries in order, ties in builder order", () => {
    const files = [
      file([{ key: "w1-late", order: 90, Component: say("W1 late") }, { key: "w1-first", order: 10, Component: say("W1 first") }]),
      file([{ key: "w2", order: 50, Component: say("W2") }]),
      file([{ key: "w3", order: 50, Component: say("W3") }, { key: "w3-first", order: 5, Component: say("W3 first") }], [{ key: "w3-settings", order: 1, Component: say("Modules") }]),
    ];
    expect(slotEntries("OVERVIEW", files).map((s) => s.key)).toEqual(["w3-first", "w1-first", "w2", "w3", "w1-late"]);
    expect(slotEntries("SETTINGS", files).map((s) => s.key)).toEqual(["w3-settings"]);
    expect(slotEntries("MINE", files)).toEqual([]);
    render(<BlendSlots kind="OVERVIEW" blend={blendDetail()} slots={slotEntries("OVERVIEW", files)} />);
    expect(screen.getAllByRole("paragraph").map((p) => p.textContent)).toEqual(["W3 first", "W1 first", "W2", "W3", "W1 late"]);
  });

  it("leaves out an entry that fails, or whose show fails, and keeps the rest", () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const slots: BlendSlot[] = [
      { key: "before", order: 1, Component: say("Before") },
      { key: "broken", order: 2, Component: Broken },
      { key: "bad-show", order: 3, show: () => { throw new Error("no"); }, Component: say("Never") },
      { key: "hidden", order: 4, show: (b) => b.has_playlist, Component: say("Hidden") },
      { key: "after", order: 5, Component: say("After") },
    ];
    render(<BlendSlots kind="OVERVIEW" blend={blendDetail({ has_playlist: false })} slots={slots} />);
    expect(screen.getAllByRole("paragraph").map((p) => p.textContent)).toEqual(["Before", "After"]);
    expect(error).toHaveBeenCalled();
    expect(visibleSlots(slots, blendDetail({ has_playlist: true })).map((s) => s.key)).toEqual(["before", "broken", "hidden", "after"]);
  });

  it("has keys that are unique across the builders' files, and the foundation's overview in W1's", () => {
    for (const kind of ["OVERVIEW", "SETTINGS", "MINE"] as const) {
      const keys = SLOT_FILES.flatMap((f) => f[kind].map((s) => s.key));
      expect(new Set(keys).size).toBe(keys.length);
    }
    expect(slotEntries("OVERVIEW").map((s) => s.key)).toEqual(expect.arrayContaining(["about", "state", "facts", "in-library"]));
  });
});

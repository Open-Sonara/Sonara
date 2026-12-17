import { afterEach, describe, expect, it, vi } from "vitest";
import { ENTITY_FIELD_TYPES } from "@/lib/flow/editor/fields";
import { blendsApi } from "./api";
import { blendRow } from "./fixtures";
import { blendPickerApi, blendPickerHint, blendPickerKeys } from "./flow";
import { blendKeys } from "./keys";

afterEach(() => vi.restoreAllMocks());

describe("the Blend picker of Sonara Flow", () => {
  it("lists every Blend the person is in, archived ones last and marked", async () => {
    const list = vi
      .spyOn(blendsApi, "list")
      .mockResolvedValueOnce({ items: [blendRow({ id: "a", status: "archived" }), blendRow({ id: "b" })], next_cursor: "more" })
      .mockResolvedValueOnce({ items: [blendRow({ id: "c", status: "paused" }), blendRow({ id: "d", status: "expired" })], next_cursor: null });
    const found = await blendPickerApi.list();
    expect(found.map((b) => [b.id, blendPickerHint(b)])).toEqual([
      ["b", undefined],
      ["c", "paused"],
      ["a", "archived"],
      ["d", "archived"],
    ]);
    expect(list.mock.calls).toEqual([[{ status: "all", limit: 100, cursor: null }], [{ status: "all", limit: 100, cursor: "more" }]]);
  });

  it("is a picker type, and is refreshed with the list of Blends", () => {
    expect(ENTITY_FIELD_TYPES.has("blend")).toBe(true);
    expect(blendPickerKeys.list.slice(0, blendKeys.list.length)).toEqual([...blendKeys.list]);
  });
});

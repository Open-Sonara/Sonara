import { describe, expect, it, vi } from "vitest";

const get = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/client", () => ({ api: { get } }));

import { vizPickerApi } from "./flow";

describe("the Flow editor's pickers", () => {
  it("lists the lights the person may use, by the server's `lights` (not `items`)", async () => {
    get.mockResolvedValueOnce({
      enabled: true,
      lights: [{ id: "a1", name: "Shelf", status: "ok", zones: [] }, { id: "b2", name: "Desk strip" }],
      settings: {},
    });
    await expect(vizPickerApi.lights()).resolves.toEqual({ items: [{ id: "a1", name: "Shelf" }, { id: "b2", name: "Desk strip" }] });
    expect(get).toHaveBeenCalledWith("/visualizer/lights");
    get.mockResolvedValueOnce({ enabled: false, reason: "off" });
    await expect(vizPickerApi.lights()).resolves.toEqual({ items: [] });
  });
});

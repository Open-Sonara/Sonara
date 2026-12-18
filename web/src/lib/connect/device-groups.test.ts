import { describe, expect, it } from "vitest";
import type { Device } from "@/lib/api/types";
import { groupDevices } from "./device-groups";

const device = (id: string, group_name: string | null = null): Device => ({
  id,
  name: id,
  device_type: "browser",
  client_name: null,
  client_version: null,
  quality_override: null,
  last_active_at: null,
  created_at: "2026-12-01T00:00:00Z",
  online: false,
  active: false,
  group_name,
});

describe("groupDevices", () => {
  it("keeps one unnamed group without groups", () => {
    expect(groupDevices([device("a"), device("b")])).toEqual([{ name: null, devices: [device("a"), device("b")] }]);
    expect(groupDevices([])).toEqual([]);
  });

  it("lists groups by name, the rest last, and keeps the order inside", () => {
    const groups = groupDevices([device("a"), device("b", "Work"), device("c", "Home"), device("d", "Work")]);
    expect(groups.map((g) => [g.name, g.devices.map((d) => d.id)])).toEqual([
      ["Home", ["c"]],
      ["Work", ["b", "d"]],
      [null, ["a"]],
    ]);
  });
});

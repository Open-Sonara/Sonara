import type { Device } from "@/lib/api/types";

export interface DeviceGroup {
  /** null: the devices without a group. */
  name: string | null;
  devices: Device[];
}

/** Devices by their group, groups by name and the ones without a group last; the order within a group stays. */
export function groupDevices(devices: Device[]): DeviceGroup[] {
  const groups = new Map<string | null, Device[]>();
  for (const device of devices) {
    const name = device.group_name ?? null;
    const group = groups.get(name);
    if (group) group.push(device);
    else groups.set(name, [device]);
  }
  return [...groups]
    .map(([name, list]) => ({ name, devices: list }))
    .sort((a, b) => Number(a.name === null) - Number(b.name === null) || (a.name ?? "").localeCompare(b.name ?? ""));
}

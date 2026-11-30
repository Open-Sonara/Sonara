import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const NEW_ID = "99999999-8888-7777-6666-555555555555";
const OLD_ID = "11111111-2222-3333-4444-555555555555";

const api = vi.hoisted(() => ({
  create: vi.fn(),
  remove: vi.fn(async () => undefined),
}));
vi.mock("@/lib/api/endpoints", () => ({ devicesApi: api }));

class FakeSocket {
  static readonly OPEN = 1;
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  constructor(public url: string) {}
  send() {}
  close() {
    this.readyState = 3;
  }
}

beforeEach(() => {
  vi.stubGlobal("WebSocket", FakeSocket);
  window.localStorage.clear();
  api.create.mockReset();
  api.remove.mockClear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function start(deviceType: "desktop" | "browser") {
  api.create.mockResolvedValue({ id: NEW_ID, device_type: deviceType });
  const { ConnectClient } = await import("./connect-client");
  const client = new ConnectClient("user-1", { onEvent: () => {}, onSignedOut: () => {} }, () => ({ name: "ZOEY-PC", device_type: deviceType }));
  client.start();
  return client;
}

describe("the desktop app's Connect device", () => {
  it("replaces a device an older web UI registered as a browser", async () => {
    window.localStorage.setItem("sonara.connect.device.user-1", OLD_ID);
    const client = await start("desktop");
    await vi.waitFor(() => expect(api.create).toHaveBeenCalledTimes(1), { timeout: 3000 });
    expect(api.remove).toHaveBeenCalledWith(OLD_ID);
    expect(window.localStorage.getItem("sonara.connect.device.user-1")).toBe(NEW_ID);
    expect(window.localStorage.getItem("sonara.connect.device-type.user-1")).toBe("desktop");
    client.stop();
  });

  it("keeps a device it registered as the desktop app", async () => {
    window.localStorage.setItem("sonara.connect.device.user-1", OLD_ID);
    window.localStorage.setItem("sonara.connect.device-type.user-1", "desktop");
    const client = await start("desktop");
    await new Promise((r) => setTimeout(r, 900));
    expect(api.remove).not.toHaveBeenCalled();
    expect(api.create).not.toHaveBeenCalled();
    client.stop();
  });

  it("leaves browsers' devices alone", async () => {
    window.localStorage.setItem("sonara.connect.device.user-1", OLD_ID);
    const client = await start("browser");
    await new Promise((r) => setTimeout(r, 900));
    expect(api.remove).not.toHaveBeenCalled();
    expect(api.create).not.toHaveBeenCalled();
    client.stop();
  });
});

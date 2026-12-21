import { readFileSync } from "node:fs";
import { afterEach, describe, expect, it, vi } from "vitest";
import * as client from "@/lib/api/client";
import { useConnectStore } from "@/stores/connect-store";
import { usePlayerStore } from "@/stores/player-store";
import { heardLive, startDoorbell, type Wakeable } from "./doorbell";
import { liveReport, playerClock, startPlayerLive } from "./player";
import { channelName } from "./protocol";
import { FakeBrowser, FakeTime } from "./testing";

const USER = "11111111-1111-4111-8111-111111111111";
const DEVICE = "0b9c0000-0000-4000-8000-000000000001";
const PHONE = "0b9c0000-0000-4000-8000-000000000002";
const wanted = (device_id: string, receivers = 1) => ({ type: "visualizer.session.updated", payload: { what: "wanted", device_id, receivers } });

function bell(owner = { value: true }, load?: () => Promise<Wakeable>) {
  const time = new FakeTime();
  const browser = new FakeBrowser();
  const link = { wakes: 0, stops: 0 };
  let loads = 0;
  const doorbell = startDoorbell({
    userId: USER,
    deviceId: () => DEVICE,
    owner: () => owner.value,
    load:
      load ??
      (async () => {
        loads += 1;
        return { wake: () => (link.wakes += 1), stop: () => (link.stops += 1) };
      }),
    channel: browser.factory,
    wall: time.wall,
  });
  return { time, browser, link, doorbell, owner, loads: () => loads };
}

const flush = async () => {
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
};

afterEach(() => {
  usePlayerStore.getState().reset();
});

describe("the doorbell", () => {
  it("loads the link the first time this device is wanted, then only wakes it", async () => {
    const b = bell();
    b.doorbell.heard(wanted(PHONE));
    b.doorbell.heard(wanted(DEVICE, 0));
    b.doorbell.heard({ type: "visualizer.session.updated", payload: { what: "device", device_id: DEVICE } });
    b.doorbell.heard({ type: "visualizer.started", payload: { device_id: DEVICE } });
    await flush();
    expect(b.loads()).toBe(0);
    heardLive(wanted(DEVICE));
    heardLive(wanted(DEVICE)); // while loading: once
    await flush();
    expect(b.loads()).toBe(1);
    expect(b.link.wakes).toBe(1);
    b.doorbell.heard(wanted(DEVICE));
    expect(b.link.wakes).toBe(2);
    b.doorbell.stop();
    expect(b.link.stops).toBe(1);
    heardLive(wanted(DEVICE));
    expect(b.link.wakes).toBe(2);
  });

  it("rings for a display in this browser, only in the tab that plays, and lets go when another tab does", async () => {
    const owner = { value: false };
    const b = bell(owner);
    const hello = { v: 1, from: "6f1d0000-0000-4000-8000-000000000001", to: null, session: null, m: { type: "hello", version: 1, role: "display" } };
    b.browser.post(channelName(USER), hello);
    await flush();
    expect(b.loads()).toBe(0);
    owner.value = true;
    b.browser.post(channelName(USER), hello);
    b.browser.post(channelName(USER), { ...hello, m: { type: "hello", role: "overlay" } });
    await flush();
    expect(b.loads()).toBe(1);
    b.doorbell.check();
    expect(b.link.stops).toBe(0);
    owner.value = false;
    b.doorbell.check();
    expect(b.link.stops).toBe(1);
    b.doorbell.stop();
    expect(b.browser.channels).toBe(0);
  });

  it("after a failed load, tries again only half a minute later", async () => {
    let tries = 0;
    const b = bell({ value: true }, async () => {
      tries += 1;
      throw new Error("chunk failed");
    });
    b.doorbell.heard(wanted(DEVICE));
    await flush();
    b.doorbell.heard(wanted(DEVICE));
    await flush();
    expect(tries).toBe(1);
    b.time.advance(30_000);
    b.doorbell.heard(wanted(DEVICE));
    await flush();
    expect(tries).toBe(2);
    b.doorbell.stop();
  });

  it("stays out of the first load: no codec, engine or socket in what the shell imports", () => {
    const shell = ["doorbell.ts", "player.ts", "channel.ts", "protocol.ts"];
    for (const file of shell) {
      const text = readFileSync(new URL(file, import.meta.url), "utf8");
      const imports = [...text.matchAll(/^import (?!type)[^;]*? from "([^"]+)";/gm)].map((m) => m[1]);
      for (const path of imports) {
        expect(path, `${file} imports ${path}`).not.toMatch(/visualizer\/|\.\/(frames|source-link|display-link|socket|timer|clock|index)$/);
      }
    }
  });
});

describe("the app's player as the source", () => {
  it("reads what plays from the stores and never more", () => {
    expect(playerClock.position()).toBeNull();
    expect(playerClock.trackId()).toBeNull();
    expect(playerClock.playing()).toBe(false);
  });

  it("reports without a link by POST, with this device", async () => {
    const post = vi.spyOn(client.api, "post").mockResolvedValue(undefined);
    useConnectStore.getState().setDeviceId(DEVICE);
    liveReport({ event: "started", preset_ref: "builtin:aurora", mode: "view", backend: "webgl2", cause: "person" });
    expect(post).toHaveBeenCalledWith("/visualizer/sessions/report", { event: "started", preset_ref: "builtin:aurora", mode: "view", backend: "webgl2", cause: "person", device_id: DEVICE, client: "web" });
    post.mockRejectedValue(new Error("offline"));
    expect(() => liveReport({ event: "ended" })).not.toThrow();
    await flush();
    useConnectStore.getState().setDeviceId(null);
  });

  it("a tab that doesn't play for the device never loads anything", async () => {
    useConnectStore.getState().setDeviceId(DEVICE);
    const live = startPlayerLive(USER, { owner: () => false });
    heardLive(wanted(DEVICE));
    await flush();
    live.stop();
    useConnectStore.getState().setDeviceId(null);
  });
});

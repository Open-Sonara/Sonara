import { afterEach, describe, expect, it, vi } from "vitest";
import { describeDesktop } from "@/lib/connect/device-info";
import { desktopBridge, desktopPlayback, deviceWords, inDesktopApp, type PlaybackInputs } from "./bridge";

afterEach(() => {
  delete window.sonaraDesktop;
});

const bridge = () => ({
  version: 1,
  platform: "win32",
  appVersion: "0.1.0",
  deviceName: "ZOEY-PC",
  clientName: "Sonara Desktop",
  setPlayback: vi.fn(),
  onCommand: vi.fn(() => () => {}),
});

describe("desktopBridge", () => {
  it("is null in a browser", () => {
    expect(desktopBridge()).toBeNull();
  });

  it("returns version 1 of the bridge", () => {
    window.sonaraDesktop = bridge();
    expect(desktopBridge()?.deviceName).toBe("ZOEY-PC");
  });

  it("ignores other versions and incomplete objects", () => {
    window.sonaraDesktop = { ...bridge(), version: 2 };
    expect(desktopBridge()).toBeNull();
    window.sonaraDesktop = { version: 1, setPlayback: "no" };
    expect(desktopBridge()).toBeNull();
    window.sonaraDesktop = "desktop";
    expect(desktopBridge()).toBeNull();
  });
});

describe("describeDesktop", () => {
  it("names the device after the computer, within the server's limits", () => {
    expect(describeDesktop(bridge())).toEqual({ name: "ZOEY-PC", device_type: "desktop", client_name: "Sonara Desktop", client_version: "0.1.0" });
    expect(describeDesktop({ deviceName: " ".repeat(3), clientName: "x".repeat(100), appVersion: "1".repeat(40) })).toEqual({
      name: "Sonara Desktop",
      device_type: "desktop",
      client_name: "x".repeat(64),
      client_version: "1".repeat(32),
    });
  });
});

const LOCAL: PlaybackInputs = {
  remoteName: null,
  remoteState: null,
  local: { hasQueue: true, playing: true, canPrevious: true, canNext: false },
  track: { title: "Night Drive", artist: "Aurora Lane" },
};

describe("desktopPlayback", () => {
  it("reports the local player", () => {
    expect(desktopPlayback(LOCAL)).toEqual({
      available: true,
      playing: true,
      canPrevious: true,
      canNext: false,
      title: "Night Drive",
      artist: "Aurora Lane",
      device: null,
    });
  });

  it("reports nothing to control without a queue", () => {
    expect(desktopPlayback({ ...LOCAL, local: { hasQueue: false, playing: true, canPrevious: true, canNext: true } })).toEqual({
      available: false,
      playing: false,
      canPrevious: false,
      canNext: false,
      title: null,
      artist: null,
      device: null,
    });
  });

  it("reports the other device while this window is its remote", () => {
    expect(desktopPlayback({ ...LOCAL, remoteName: "Kitchen", remoteState: { track_id: "t1", playing: false } })).toEqual({
      available: true,
      playing: false,
      canPrevious: true,
      canNext: true,
      title: "Night Drive",
      artist: "Aurora Lane",
      device: "Kitchen",
    });
    expect(desktopPlayback({ ...LOCAL, remoteName: "Kitchen", remoteState: { track_id: null } })).toMatchObject({ available: false, device: "Kitchen" });
  });
});

describe("deviceWords", () => {
  it("calls the device a computer in the desktop app and a browser elsewhere", () => {
    expect(inDesktopApp()).toBe(false);
    expect(deviceWords(false)).toMatchObject({ title: "This browser", on: "in this browser", Software: "This browser" });
    window.sonaraDesktop = bridge();
    expect(inDesktopApp()).toBe(true);
    expect(deviceWords(true)).toMatchObject({ title: "This computer", on: "on this computer", Software: "This app" });
  });
});

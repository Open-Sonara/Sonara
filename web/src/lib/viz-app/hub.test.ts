import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ConnectState, Device, VideoLink } from "@/lib/api/types";
import { setPositionReader } from "@/lib/player/position";
import type { Track } from "@/lib/player/types";
import { useConnectStore } from "@/stores/connect-store";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { usePlayerStore } from "@/stores/player-store";
import { useVideoStore } from "@/stores/video-store";
import { pageHub, playerClock } from "./hub";

const track = { id: "t1", title: "Song", artists: [], album: null, duration_ms: 200_000 } as unknown as Track;

function plays(on = true) {
  usePlayerStore.setState({ queue: [{ uid: "u1", track }] as never, index: 0, isPlaying: on, currentTime: 12, duration: 0 });
}

function elsewhere(state: Partial<ConnectState> = {}) {
  useConnectStore.setState({
    status: "connected",
    deviceId: "here",
    activeDeviceId: "tv",
    devices: [{ id: "tv", name: "TV", online: true } as Device],
    state: { device_id: "tv", track_id: "t9", playing: true, position_ms: 30_000, duration_ms: 90_000, ...state } as ConnectState,
    stateAt: Date.now() - 2_000,
  });
}

beforeEach(() => {
  usePlayerStore.setState({ queue: [], index: -1, isPlaying: false, currentTime: 0, duration: 0 });
  useConnectStore.getState().reset();
  useVideoStore.setState({ active: null, phase: null });
  usePlaybackSettings.setState({ speedOverride: null });
});
afterEach(() => {
  setPositionReader(null);
  vi.useRealTimers();
});

describe("the clock of the page's analysis", () => {
  it("is empty without music", () => {
    const clock = playerClock();
    expect([clock.position(), clock.duration(), clock.playing(), clock.trackId(), clock.audible?.()]).toEqual([null, 0, false, null, true]);
  });

  it("follows this page's player, with the exact position when there is one", () => {
    plays();
    const clock = playerClock();
    expect([clock.position(), clock.duration(), clock.playing(), clock.rate(), clock.trackId()]).toEqual([12, 200, true, 1, "t1"]);
    setPositionReader(() => 12.345);
    usePlaybackSettings.setState({ speedOverride: 1.5 });
    usePlayerStore.setState({ duration: 199.5 });
    expect([clock.position(), clock.duration(), clock.rate()]).toEqual([12.345, 199.5, 1.5]);
  });

  it("follows the device that holds playback, whose sound isn't here", () => {
    vi.useFakeTimers({ now: 1_800_000_000_000 });
    plays(false);
    elsewhere();
    const clock = playerClock();
    expect([clock.position(), clock.duration(), clock.playing(), clock.trackId(), clock.audible?.()]).toEqual([32, 90, true, "t9", false]);
    useConnectStore.setState({ state: null }); // it hasn't said anything yet
    expect([clock.position(), clock.playing(), clock.trackId()]).toEqual([null, false, null]);
  });

  it("knows that an embedded video makes its own sound, and Sonara's own video doesn't", () => {
    plays();
    const clock = playerClock();
    const link = (type: string) => ({ video: { playback: { type } } }) as unknown as VideoLink;
    useVideoStore.setState({ active: { trackId: "t1", link: link("youtube"), startS: 0, seamless: true }, phase: "syncing" });
    expect(clock.audible?.()).toBe(true); // the song still plays
    useVideoStore.setState({ phase: "video" });
    expect(clock.audible?.()).toBe(false);
    useVideoStore.setState({ active: { trackId: "t1", link: link("file"), startS: 0, seamless: true } });
    expect(clock.audible?.()).toBe(true);
  });

  it("is one hub for the whole page, which does nothing while nobody looks", async () => {
    const [a, b] = await Promise.all([pageHub(), pageHub()]);
    expect(a).toBe(b);
    expect(a.needs).toBeNull();
    const look = a.subscribe({ levels: true });
    expect(a.needs).not.toBeNull();
    look.stop();
    expect(a.needs).toBeNull();
  });
});

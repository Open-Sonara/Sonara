import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { PlaybackEventBatchRequest, PlaybackEventRequest } from "@/lib/api/types";

const api = vi.hoisted(() => ({ event: vi.fn(), events: vi.fn() }));
vi.mock("@/lib/api/endpoints", () => ({ playbackApi: api }));

import { cutOffPlays, forgetWaitingPlays, leaveReporting, playingOffline, playOutbox, setActiveReporter, setReportingSession, watchConnection } from "./play-reporting";

/** Phase 43: whose plays are reported, and what stays on the device when someone leaves. */

const away = () => new ApiError({ status: 0, code: "network_error", message: "offline" });
const play = (id: string): PlaybackEventRequest => ({ client_event_id: id, track_id: "t1", started_at: new Date().toISOString(), played_ms: 60_000, final: true, context: null });
const sent = () => [...api.events.mock.calls.flatMap(([body]) => (body as PlaybackEventBatchRequest).events.map((e) => e.client_event_id))];
const settle = () => vi.advanceTimersByTimeAsync(0);

beforeEach(async () => {
  vi.useFakeTimers();
  localStorage.clear();
  api.event.mockReset().mockRejectedValue(away());
  api.events.mockReset().mockResolvedValue({ results: [] });
  setReportingSession({ account: "me", version: 2, client: "web" });
  await settle();
});
afterEach(async () => {
  setActiveReporter(null);
  setReportingSession({ account: null });
  await playOutbox.clear();
  vi.useRealTimers();
});

describe("signing out", () => {
  it("ends the play under way and gives it a moment, then nothing of the person stays", async () => {
    api.event.mockResolvedValue({ recorded: true });
    setActiveReporter(null, () => {
      cutOffPlays.save({ id: "last", trackId: "t1", position: 30, at: Date.now() });
      void playOutbox.deliver(play("last"), { keepalive: false });
    });
    await leaveReporting();
    expect(api.event).toHaveBeenCalledTimes(1);
    expect(localStorage.length).toBe(0);
    await playOutbox.deliver(play("nobody's"), { keepalive: false }).catch(() => undefined);
    setReportingSession({ account: "me" });
    await settle();
    expect(sent()).toEqual([]);
  });

  it("doesn't wait for a server that doesn't answer", async () => {
    api.event.mockReturnValue(new Promise(() => undefined));
    void playOutbox.deliver(play("a"), { keepalive: false });
    const left = vi.fn();
    void leaveReporting().then(left);
    await vi.advanceTimersByTimeAsync(2_000);
    expect(left).toHaveBeenCalled();
  });
});

describe("playing offline", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    setReportingSession({ away: false });
  });

  it("is when the browser has no network, or the app says its server is out of reach", () => {
    expect(playingOffline()).toBe(false);
    setReportingSession({ away: true }); // Sonara Desktop: there is a network, but not the server's
    expect(playingOffline()).toBe(true);
    setReportingSession({ away: false });
    expect(playingOffline()).toBe(false);
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    expect(playingOffline()).toBe(true);
  });
});

describe("the play that was cut off", () => {
  it("is remembered for the person it's of", () => {
    const cut = { id: "a", trackId: "t1", position: 30, at: Date.now() };
    cutOffPlays.save(cut);
    expect(cutOffPlays.load()).toEqual(cut);
    setReportingSession({ account: "you" });
    expect(cutOffPlays.load()).toBeNull();
    localStorage.setItem("sonara.player.cut-off", "{");
    expect(cutOffPlays.load()).toBeNull();
  });

  it("goes with the history, like the plays that wait", async () => {
    cutOffPlays.save({ id: "a", trackId: "t1", position: 30, at: Date.now() });
    await playOutbox.deliver(play("a"), { keepalive: false });
    await forgetWaitingPlays(new Date(Date.now() - 1000));
    expect(cutOffPlays.load()).toBeNull();
    await playOutbox.flush();
    expect(sent()).toEqual([]);
  });
});

it("sends what waits when the connection is back or the page is shown", async () => {
  const stop = watchConnection();
  await playOutbox.deliver(play("a"), { keepalive: false });
  window.dispatchEvent(new Event("online"));
  await settle();
  expect(sent()).toEqual(["a"]);
  await playOutbox.deliver(play("b"), { keepalive: false });
  document.dispatchEvent(new Event("visibilitychange"));
  await settle();
  expect(sent()).toEqual(["a", "b"]);
  stop();
  await playOutbox.deliver(play("c"), { keepalive: false });
  window.dispatchEvent(new Event("online"));
  await settle();
  expect(sent()).toEqual(["a", "b"]);
});

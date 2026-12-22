import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { PlaybackDiagnosticsRequest, PlaybackEventRequest } from "@/lib/api/types";
import { currentPlayId, expectPlay, handOverPlay, playOutbox, setReportingSession } from "@/lib/player/play-reporting";
import { DEFAULT_PLAYBACK } from "@/lib/player/sound";
import type { Track } from "@/lib/player/types";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { AudioEngine } from "./audio-engine";

/**
 * Phase 43: what the server is told about plays, with the whole player at work: the store, the two decks and the
 * events a browser sends. jsdom plays nothing, so the audio elements here are stand-ins that "play" on a fake clock.
 */

const server = vi.hoisted(() => ({
  version: 2 as number | undefined,
  plays: [] as PlaybackEventRequest[],
  diagnostics: [] as PlaybackDiagnosticsRequest[],
  down: false,
}));

vi.mock("@/lib/auth/auth-provider", () => {
  const user = { id: "me" };
  return { useAuth: () => ({ user, preferences: null, features: server.version === undefined ? {} : { playback_events: server.version } }) };
});
vi.mock("@/lib/api/endpoints", async (original) => ({
  ...(await original<typeof import("@/lib/api/endpoints")>()),
  playbackApi: {
    event: async (body: PlaybackEventRequest) => {
      if (server.down) throw new TypeError("Failed to fetch");
      server.plays.push(body);
      return { recorded: true, counted: false, completed: false, skipped: false };
    },
    events: async ({ events }: { events: PlaybackEventRequest[] }) => {
      if (server.down) throw new TypeError("Failed to fetch");
      server.plays.push(...events);
      return { results: events.map((e) => ({ client_event_id: e.client_event_id, status: "recorded" })) };
    },
    diagnostics: async (body: PlaybackDiagnosticsRequest) => {
      server.diagnostics.push(body);
      return { recorded: true };
    },
  },
  eqApi: { lookupTrackEqs: async () => ({ items: [] }) },
}));

const LENGTH = 200;
const track = (n: number): Track => ({
  id: `t${n}`,
  title: `Song ${n}`,
  artists: [{ id: "a1", name: "Kaito" }],
  album: null,
  duration_ms: LENGTH * 1000,
  artwork_url: null,
  stream_url: `/api/v1/tracks/t${n}/stream`,
});

// --- audio elements that play on the fake clock -------------------------------------------------------------------

interface Media {
  at: number;
  ready: boolean;
  paused: boolean;
  ended: boolean;
  rate: number;
  /** Waiting for data in the middle of the song. */
  stalled: boolean;
}

let players = new Map<HTMLMediaElement, Media>();
/** How long a song takes to load (ms). */
let loadingTakes = 100;
/** Where a song that starts playing is when "playing" arrives (s): a busy browser tells it a moment late. */
let playingLate = 0;
const names = ["currentTime", "duration", "paused", "ended", "readyState", "playbackRate"] as const;
const originals = new Map(names.map((name) => [name, Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, name)!]));

function of(el: HTMLMediaElement): Media {
  let media = players.get(el);
  if (!media) players.set(el, (media = { at: 0, ready: false, paused: true, ended: false, rate: 1, stalled: false }));
  return media;
}
/** Browsers send their events after the fact. */
const tell = (el: HTMLMediaElement, ...events: string[]) => setTimeout(() => events.forEach((name) => el.dispatchEvent(new Event(name))), 0);

function install() {
  players = new Map();
  loadingTakes = 100;
  playingLate = 0;
  const define = (name: (typeof names)[number], get: (m: Media) => unknown, set?: (el: HTMLMediaElement, value: number) => void) =>
    Object.defineProperty(HTMLMediaElement.prototype, name, {
      configurable: true,
      get(this: HTMLMediaElement) {
        return get(of(this));
      },
      set(this: HTMLMediaElement, value: number) {
        set?.(this, value);
      },
    });
  define("duration", (m) => (m.ready ? LENGTH : Number.NaN));
  define("paused", (m) => m.paused);
  define("ended", (m) => m.ended);
  define("readyState", (m) => (m.ready ? 4 : 0));
  define("currentTime", (m) => m.at, (el, value) => {
    const m = of(el);
    m.at = Math.min(LENGTH, value);
    m.ended = false;
    tell(el, "seeking", "timeupdate", "seeked", ...(m.paused ? [] : ["playing"]));
  });
  define("playbackRate", (m) => m.rate, (el, value) => {
    const m = of(el);
    if (m.rate === value) return;
    m.rate = value;
    tell(el, "ratechange");
  });
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(function (this: HTMLMediaElement) {
    Object.assign(of(this), { at: 0, ready: false, paused: true, ended: false, stalled: false });
    const src = this.getAttribute("src");
    if (!src) return;
    setTimeout(() => {
      if (this.getAttribute("src") !== src) return;
      of(this).ready = true;
      if (!of(this).paused) of(this).at += playingLate;
      for (const name of ["loadedmetadata", "durationchange", "canplay", ...(of(this).paused ? [] : ["playing"])]) this.dispatchEvent(new Event(name));
    }, loadingTakes);
  });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(function (this: HTMLMediaElement) {
    const m = of(this);
    if (m.paused) {
      if (m.ended) Object.assign(m, { at: 0, ended: false });
      m.paused = false;
      tell(this, "play", ...(m.ready ? ["playing"] : []));
    }
    return Promise.resolve();
  });
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(function (this: HTMLMediaElement) {
    const m = of(this);
    if (m.paused) return;
    m.paused = true;
    tell(this, "timeupdate", "pause");
  });
}

/** Lets `seconds` go by at the clock; updates come every `every` ms, as a browser sends them. */
async function listen(seconds: number, every = 250) {
  await act(async () => {
    for (let left = Math.round(seconds * 1000); left > 0; left -= every) {
      const ms = Math.min(every, left);
      await vi.advanceTimersByTimeAsync(ms);
      for (const [el, m] of players) {
        if (m.paused || !m.ready || m.stalled || m.ended) continue;
        m.at = Math.min(LENGTH, m.at + (ms / 1000) * m.rate);
        el.dispatchEvent(new Event("timeupdate"));
        if (m.at < LENGTH) continue;
        Object.assign(m, { paused: true, ended: true });
        el.dispatchEvent(new Event("pause"));
        el.dispatchEvent(new Event("ended"));
      }
    }
  });
}

const decks = () => [...document.querySelectorAll<HTMLAudioElement>('[data-testid="audio-deck"]')];
const playing = () => decks().find((d) => !of(d).paused)!;
const player = () => usePlayerStore.getState();
const does = (fn: () => void) => act(async () => {
  fn();
  await vi.advanceTimersByTimeAsync(20);
});
/** How long a play took at the clock, from its start to its end (the moments `does` takes aside). */
const took = (play: PlaybackEventRequest) => Math.round((Date.parse(play.ended_at!) - Date.parse(play.started_at)) / 500) * 500;
/** The last report of each play, in the order they began. */
const plays = () => [...new Map(server.plays.map((p) => [p.client_event_id, p])).values()];

async function start(tracks = [track(1), track(2), track(3)], options: Parameters<ReturnType<typeof player>["setQueue"]>[2] = {}) {
  render(<AudioEngine />);
  await does(() => player().setQueue(tracks, 0, options));
  await does(() => vi.advanceTimersByTime(loadingTakes));
}

beforeEach(async () => {
  vi.useFakeTimers({ now: Date.parse("2026-11-27T20:00:00Z") });
  install();
  Object.assign(server, { version: 2, down: false });
  window.localStorage.clear();
  usePlayerStore.setState({ ...initialPlayerData });
  usePlaybackSettings.setState({ prefs: { ...DEFAULT_PLAYBACK, crossfade_s: 0 }, formats: [], sleep: null, dirty: false, speedOverride: null });
  await playOutbox.clear();
  server.plays = [];
  server.diagnostics = [];
});

afterEach(async () => {
  cleanup();
  await vi.advanceTimersByTimeAsync(100);
  setReportingSession({ account: null });
  for (const [name, descriptor] of originals) Object.defineProperty(HTMLMediaElement.prototype, name, descriptor);
  vi.useRealTimers();
});

describe("what the player reports", () => {
  it("a song begun from its start as heard from the start, though \"playing\" arrives a moment late", async () => {
    playingLate = 0.009;
    await start([track(1), track(2)]);
    await listen(20);
    await does(() => player().next());
    expect(plays()[0]).toMatchObject({ track_id: "t1", final: true, start_position_ms: 0 });
  });

  it("one play per song, with what it knows about it", async () => {
    await start([track(1), track(2)], { source: { kind: "mix", ref: "daily-1" } });
    await listen(LENGTH + 30);
    const [first, second] = plays();
    expect(first).toMatchObject({ track_id: "t1", final: true, client: "web", offline: false, shuffle: false, repeat_mode: "off", source_kind: "mix", source_ref: "daily-1", pauses: 0, seeks: 0, start_position_ms: 0, end_position_ms: 200_000 });
    expect(first.played_ms).toBe(200_000);
    expect(first.wall_ms).toBe(200_000);
    expect(first.covered_ms).toBe(200_000);
    expect(took(first)).toBe(200_000);
    expect(second).toMatchObject({ track_id: "t2", final: false });
  });

  it("leaves a pause out", async () => {
    await start();
    await listen(20);
    await does(() => player().pause());
    await listen(600);
    await does(() => player().play());
    await listen(10);
    await does(() => player().next());
    expect(plays()[0]).toMatchObject({ track_id: "t1", final: true, played_ms: 30_000, wall_ms: 30_000, covered_ms: 30_000, pauses: 1, seeks: 0 });
  });

  it("leaves waiting for data out, and counts it for the diagnostics", async () => {
    await start();
    await listen(20);
    const el = playing();
    await does(() => {
      of(el).stalled = true;
      el.dispatchEvent(new Event("waiting"));
    });
    expect(player().status).toBe("buffering");
    await listen(7);
    await does(() => {
      of(el).stalled = false;
      el.dispatchEvent(new Event("playing"));
    });
    await listen(10);
    await does(() => player().next());
    expect(plays()[0]).toMatchObject({ played_ms: 30_000, wall_ms: 30_000, pauses: 0 });
    expect(server.diagnostics[0]).toMatchObject({ client: "web", delivery: "stream", stalls: 1 });
    expect(server.diagnostics[0].stalled_ms).toBeGreaterThanOrEqual(7_000);
    expect(server.diagnostics[0].stalled_ms).toBeLessThan(7_100);
    expect(server.diagnostics[0].startup_ms).toBeGreaterThanOrEqual(90);
    expect(JSON.stringify(server.diagnostics)).not.toContain("t1");
  });

  it("leaves out what a seek forward jumps over", async () => {
    await start();
    await listen(10);
    await does(() => player().seek(150));
    await listen(10);
    await does(() => player().next());
    expect(plays()[0]).toMatchObject({ played_ms: 20_000, covered_ms: 20_000, end_position_ms: 160_000, seeks: 1 });
  });

  it("counts a part heard twice as time, but once as a part of the song", async () => {
    await start();
    await listen(60);
    await does(() => player().seek(30));
    await listen(60);
    await does(() => player().next());
    expect(plays()[0]).toMatchObject({ played_ms: 120_000, covered_ms: 90_000, end_position_ms: 90_000, seeks: 1 });
  });

  it("knows the speed, also when it changes in the middle", async () => {
    usePlaybackSettings.setState({ prefs: { ...DEFAULT_PLAYBACK, crossfade_s: 0, speed: 2 } });
    await start();
    await listen(30); // 60 s of the song
    await does(() => usePlaybackSettings.setState({ prefs: { ...DEFAULT_PLAYBACK, crossfade_s: 0, speed: 0.5 } }));
    await listen(30); // 15 s
    await does(() => player().next());
    expect(plays()[0]).toMatchObject({ played_ms: 75_000, wall_ms: 60_000, covered_ms: 75_000, speed: 1.25 });
  });

  it("tells a song that fades out by what was heard of it alone, once the fade is over", async () => {
    usePlaybackSettings.setState({ prefs: { ...DEFAULT_PLAYBACK, crossfade_s: 6 } });
    await start();
    await listen(LENGTH - 6);
    expect(player().index).toBe(1);
    expect(plays()[0]).toMatchObject({ track_id: "t1", final: false });
    await listen(10);
    const first = plays()[0];
    expect(first).toMatchObject({ track_id: "t1", final: true, played_ms: 194_000, covered_ms: 194_000 });
    expect(first.crossfade_ms).toBeGreaterThan(5_000);
    expect(first.crossfade_ms).toBeLessThanOrEqual(6_000);
    expect(took(first)).toBe(194_000);
    await listen(10);
    expect(plays().map((p) => p.track_id)).toEqual(["t1", "t2"]);
  });

  it("goes on with the same play when the listener goes back while it fades", async () => {
    usePlaybackSettings.setState({ prefs: { ...DEFAULT_PLAYBACK, crossfade_s: 6 } });
    await start();
    await listen(LENGTH - 6);
    await listen(2);
    await does(() => player().previous());
    expect(player().index).toBe(0);
    await does(() => player().seek(100));
    await listen(20);
    await does(() => player().jumpTo(2));
    const [first, second] = plays();
    expect(plays().map((p) => p.track_id)).toEqual(["t1", "t2"]);
    expect(first).toMatchObject({ final: true, seeks: 1 });
    expect(first.played_ms).toBeGreaterThanOrEqual(216_000 - 250);
    expect(first.played_ms).toBeLessThanOrEqual(216_250);
    expect(first).not.toHaveProperty("crossfade_ms");
    expect(second).toMatchObject({ final: true });
    expect(second.played_ms).toBeLessThanOrEqual(2_250);
  });

  it("tells every turn of repeat one as its own play, also at double speed", async () => {
    usePlaybackSettings.setState({ prefs: { ...DEFAULT_PLAYBACK, crossfade_s: 0, speed: 2 } });
    usePlayerStore.setState({ repeat: "one" });
    await start([track(1), track(2)]);
    await listen(330);
    const all = plays();
    expect(all).toHaveLength(4);
    expect(all.map((p) => p.track_id)).toEqual(["t1", "t1", "t1", "t1"]);
    for (const play of all.slice(0, 3)) expect(play).toMatchObject({ final: true, played_ms: 200_000, wall_ms: 100_000, speed: 2, repeat_mode: "one", seeks: 0 });
    for (let i = 1; i < 3; i += 1) expect(Date.parse(all[i].started_at)).toBeGreaterThanOrEqual(Date.parse(all[i - 1].ended_at!));
  });

  it("says where it is when the page is hidden, and counts on while updates come seconds apart", async () => {
    await start();
    await listen(5);
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    await does(() => document.dispatchEvent(new Event("visibilitychange")));
    expect(plays()).toMatchObject([{ final: false, played_ms: 5_000 }]);
    await listen(60, 5_000);
    visibility.mockReturnValue("visible");
    await does(() => document.dispatchEvent(new Event("visibilitychange")));
    await listen(5);
    await does(() => player().next());
    expect(plays()[0]).toMatchObject({ played_ms: 70_000, covered_ms: 70_000, seeks: 0 });
  });

  it("“next” on the last song ends the play", async () => {
    await start([track(1)]);
    await listen(20);
    await does(() => player().next());
    expect(plays()).toMatchObject([{ track_id: "t1", final: true, played_ms: 20_000 }]);
  });

  it("tells servers before 1.15 only what they know, and no diagnostics", async () => {
    server.version = undefined;
    await start([track(1), track(2)], { source: { kind: "radio" } });
    await listen(20);
    await does(() => player().next());
    expect(Object.keys(plays()[0]).sort()).toEqual(["client_event_id", "context", "final", "played_ms", "started_at", "track_id"]);
    expect(server.diagnostics).toEqual([]);
  });
});

describe("a play that goes on elsewhere", () => {
  it("goes on after a reload, from where the player was", async () => {
    await start();
    await listen(40);
    await does(() => window.dispatchEvent(new Event("pagehide")));
    expect(plays()).toMatchObject([{ track_id: "t1", final: true, interrupted: true, played_ms: 40_000 }]);
    cleanup();
    players = new Map();
    setReportingSession({ account: null });

    // The page is there again: the player remembers the song and its place, the listener presses play.
    render(<AudioEngine />);
    await does(() => vi.advanceTimersByTime(loadingTakes));
    expect(player().isPlaying).toBe(false);
    await does(() => player().play());
    await listen(20);
    await does(() => player().next());
    const [before, after] = plays();
    expect(after).toMatchObject({ track_id: "t1", final: true, continues: before.client_event_id, played_ms: 20_000 });
    expect(after.start_position_ms).toBeGreaterThan(35_000);
  });

  it("is handed to another device, and taken over from one", async () => {
    await start();
    await listen(30);
    const mine = currentPlayId("t1");
    expect(mine).toBe(plays()[0].client_event_id);
    expect(currentPlayId("t2")).toBeNull();
    await does(() => {
      handOverPlay();
      player().pause();
    });
    expect(plays()).toMatchObject([{ client_event_id: mine, final: true, interrupted: true, played_ms: 30_000 }]);

    // It comes back later, further on in the song.
    await does(() => {
      player().seek(90);
      expectPlay({ id: "theirs", trackId: "t1", position: 90 });
      player().play();
    });
    await listen(10);
    await does(() => player().next());
    expect(plays()[1]).toMatchObject({ track_id: "t1", continues: "theirs", start_position_ms: 90_000 });
  });
});

describe("when the server can't be reached", () => {
  it("keeps plays and tells them later, while the music plays on", async () => {
    server.down = true;
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    await start();
    await listen(LENGTH + 50);
    expect(player().index).toBe(1);
    expect(player().isPlaying).toBe(true);
    expect(server.plays).toEqual([]);

    server.down = false;
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    await does(() => window.dispatchEvent(new Event("online")));
    await listen(1);
    expect(plays()).toMatchObject([{ track_id: "t1", final: true, played_ms: 200_000, offline: true }, { track_id: "t2", offline: true }]);
    expect(server.plays.filter((p) => p.track_id === "t1")).toHaveLength(1);
  });
});

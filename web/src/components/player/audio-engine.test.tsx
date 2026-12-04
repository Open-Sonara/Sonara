import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DEFAULT_PLAYBACK } from "@/lib/player/sound";
import type { Track } from "@/lib/player/types";
import { videoEngine } from "@/lib/player/video-bridge";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { AudioEngine } from "./audio-engine";

/**
 * Phase 34: the decks stop downloading what the player moved away from, buffer the next track only when allowed,
 * and mark that load as `purpose=prefetch`. jsdom doesn't play media: play/pause/load are stubbed, and the element
 * properties a test needs (paused, currentTime, duration, readyState) are set on the element.
 */

// No one signed in: no saved preferences, no songs' own EQs fetched.
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: null, preferences: null }) }));

const track = (n: number): Track => ({
  id: `t${n}`,
  title: `Song ${n}`,
  artists: [{ id: "a1", name: "Kaito" }],
  album: null,
  duration_ms: 200_000,
  artwork_url: null,
  stream_url: `/api/v1/tracks/t${n}/stream`,
});

const decks = () => [...document.querySelectorAll<HTMLAudioElement>('[data-testid="audio-deck"]')];
/** The deck holding a track, by its source. */
const deckWith = (id: string) => decks().find((d) => d.getAttribute("src")?.includes(`/tracks/${id}/stream`)) ?? null;

/** Sets media properties jsdom doesn't move on its own. */
function media(el: HTMLMediaElement, props: Partial<Record<"paused" | "currentTime" | "duration" | "readyState" | "ended", number | boolean>>) {
  for (const [name, value] of Object.entries(props)) Object.defineProperty(el, name, { configurable: true, get: () => value, set: () => undefined });
}

let loaded: { el: HTMLMediaElement; src: string | null }[] = [];

beforeEach(() => {
  loaded = [];
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(function (this: HTMLMediaElement) {
    loaded.push({ el: this, src: this.getAttribute("src") });
  });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(() => Promise.resolve());
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
  usePlayerStore.setState({ ...initialPlayerData });
  usePlaybackSettings.setState({ prefs: DEFAULT_PLAYBACK, formats: [], sleep: null, dirty: false });
});

afterEach(() => {
  vi.useRealTimers();
  delete (navigator as Navigator & { connection?: unknown }).connection;
});

function start(tracks = [track(1), track(2), track(3)], options: { repeat?: "off" | "one" | "all" } = {}) {
  render(<AudioEngine />);
  act(() => {
    usePlayerStore.getState().setQueue(tracks, 0, { autoplay: false });
    if (options.repeat) usePlayerStore.setState({ repeat: options.repeat });
  });
}

/** Buffers the next track now (what the engine does 30 s before the end; the video handoff asks the same way). */
const preloadNow = () => act(() => videoEngine()!.preloadNext());

describe("the audio engine's transfers", () => {
  it("buffers the next track with purpose=prefetch, and a skip to it lets go of the old track", () => {
    start();
    const [a, b] = decks();
    expect(a.getAttribute("src")).toContain("/tracks/t1/stream");
    expect(b.hasAttribute("src")).toBe(false);

    preloadNow();
    expect(b.getAttribute("src")).toContain("/tracks/t2/stream");
    expect(new URLSearchParams(b.getAttribute("src")!.split("?")[1]).get("purpose")).toBe("prefetch");

    act(() => usePlayerStore.getState().next());
    // Switched to the buffered deck (it keeps its URL); the old deck dropped its source and was reloaded empty.
    expect(deckWith("t2")).toBe(b);
    expect(a.hasAttribute("src")).toBe(false);
    expect(loaded.at(-1)).toEqual({ el: a, src: null });
  });

  it("lets go of the finished track after a gapless switch", () => {
    start();
    const [a, b] = decks();
    act(() => usePlayerStore.getState().play());
    preloadNow();
    act(() => {
      a.dispatchEvent(new Event("ended"));
    });
    expect(usePlayerStore.getState().index).toBe(1);
    expect(deckWith("t2")).toBe(b);
    expect(a.hasAttribute("src")).toBe(false);
  });

  it("keeps the source when repeat one plays the song again on the same deck", () => {
    start([track(1), track(2)], { repeat: "one" });
    const [a, b] = decks();
    act(() => usePlayerStore.getState().play());
    preloadNow();
    expect(b.hasAttribute("src")).toBe(false);
    act(() => {
      a.dispatchEvent(new Event("ended"));
    });
    expect(usePlayerStore.getState().index).toBe(0);
    expect(usePlayerStore.getState().isPlaying).toBe(true);
    expect(a.getAttribute("src")).toContain("/tracks/t1/stream");
  });

  it("lets go of the old track only once a crossfade has finished", () => {
    vi.useFakeTimers();
    usePlaybackSettings.setState({ prefs: { ...DEFAULT_PLAYBACK, crossfade_s: 4 } });
    start();
    const [a, b] = decks();
    preloadNow();
    media(b, { readyState: 4 });
    media(a, { paused: false, duration: 200, currentTime: 197, readyState: 4 });
    act(() => {
      a.dispatchEvent(new Event("timeupdate"));
    });
    // The fade runs for 3 s: halfway, the old track still plays and keeps its source.
    expect(usePlayerStore.getState().index).toBe(1);
    act(() => {
      vi.advanceTimersByTime(1500);
    });
    expect(a.getAttribute("src")).toContain("/tracks/t1/stream");
    act(() => {
      vi.advanceTimersByTime(1700);
    });
    expect(a.hasAttribute("src")).toBe(false);
    expect(deckWith("t2")).toBe(b);
  });

  it("doesn't buffer ahead when set to never, and stops a buffered track when turned off", () => {
    start();
    const [, b] = decks();
    preloadNow();
    expect(b.getAttribute("src")).toContain("/tracks/t2/stream");
    act(() => usePlaybackSettings.getState().patch({ preload_next: "off" }));
    expect(b.hasAttribute("src")).toBe(false);
    preloadNow();
    expect(b.hasAttribute("src")).toBe(false);
    // The next track then loads on the playing deck when its turn comes.
    act(() => usePlayerStore.getState().next());
    expect(decks()[0].getAttribute("src")).toContain("/tracks/t2/stream");
  });

  it("holds back on a connection the browser reports as cellular in auto, not with always", () => {
    Object.defineProperty(navigator, "connection", { configurable: true, value: { type: "cellular", saveData: false } });
    start();
    const [, b] = decks();
    preloadNow();
    expect(b.hasAttribute("src")).toBe(false);
    act(() => usePlaybackSettings.getState().patch({ preload_next: "always" }));
    preloadNow();
    expect(b.getAttribute("src")).toContain("/tracks/t2/stream");
  });

  it("stops a buffered track that no longer comes next after a jump", () => {
    start();
    const [a, b] = decks();
    preloadNow();
    act(() => usePlayerStore.getState().jumpTo(2));
    // t3 is last: nothing comes next, so the buffered t2 goes.
    expect(a.getAttribute("src")).toContain("/tracks/t3/stream");
    expect(b.hasAttribute("src")).toBe(false);
  });
});

describe("playing in the background on iPhone and iPad", () => {
  const IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0 Mobile/15E148 Safari/604.1";
  let contexts = 0;
  const original = Object.getOwnPropertyDescriptor(window.navigator, "userAgent");

  beforeEach(() => {
    contexts = 0;
    // A constructor that counts and then fails: the engine keeps plain playback when Web Audio can't start.
    vi.stubGlobal("AudioContext", function FakeAudioContext() {
      contexts += 1;
      throw new Error("no Web Audio in this test");
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    if (original) Object.defineProperty(window.navigator, "userAgent", original);
    else delete (window.navigator as { userAgent?: string }).userAgent;
    delete (window.navigator as Navigator & { audioSession?: unknown }).audioSession;
    window.localStorage.clear();
  });

  const asIphone = () => Object.defineProperty(window.navigator, "userAgent", { configurable: true, get: () => IPHONE });

  it("plays without Web Audio there (iOS stops it in the background) and asks for a media audio session", () => {
    asIphone();
    const session = { type: "auto" };
    Object.defineProperty(window.navigator, "audioSession", { configurable: true, value: session });
    start();
    act(() => usePlayerStore.getState().play());
    expect(contexts).toBe(0);
    expect(session.type).toBe("playback");
  });

  it("processes the sound when chosen on the device, and everywhere else", () => {
    asIphone();
    window.localStorage.setItem("sonara:sound-processing-in-foreground", "1");
    start();
    act(() => usePlayerStore.getState().play());
    expect(contexts).toBe(1);
  });
});

describe("a song that was only restored, never played", () => {
  /** The deck's currentTime, recording what the engine sets (jsdom doesn't seek). */
  function seekable(el: HTMLMediaElement, initial: number) {
    const sets: number[] = [];
    let now = initial;
    Object.defineProperty(el, "currentTime", {
      configurable: true,
      get: () => now,
      set: (value: number) => {
        sets.push(value);
        now = value;
      },
    });
    return sets;
  }

  it("stays paused at its start when its saved position is past its end, instead of starting the next song", () => {
    render(<AudioEngine />);
    // Another device's saved position (from the song before: the server kept it when the index moved on) is past
    // the end of this 150 s song.
    act(() => usePlayerStore.getState().restoreQueue([track(1), track(2), track(3)], 0, { positionSeconds: 230, shuffle: false, repeat: "off", context: null }));
    const [a] = decks();
    const sets = seekable(a, 0);
    media(a, { paused: true, duration: 150, readyState: 4 });
    act(() => {
      a.dispatchEvent(new Event("loadedmetadata"));
    });
    expect(sets).toEqual([230]);
    // The browser clamps the seek to the end, and a media element at its end fires "ended", even paused.
    media(a, { ended: true });
    act(() => {
      a.dispatchEvent(new Event("timeupdate"));
      a.dispatchEvent(new Event("ended"));
    });

    const state = usePlayerStore.getState();
    expect(state.isPlaying).toBe(false);
    expect(state.index).toBe(0);
    expect(HTMLMediaElement.prototype.play).not.toHaveBeenCalled();
    // Back at the start of the song, ready for play.
    expect(sets.at(-1)).toBe(0);
    expect(state.currentTime).toBe(0);
  });

  it("still moves on to the next song when one that played reaches its end", () => {
    start();
    const [a] = decks();
    act(() => usePlayerStore.getState().play());
    media(a, { paused: false, duration: 200, currentTime: 200, readyState: 4 });
    act(() => {
      a.dispatchEvent(new Event("playing"));
    });
    media(a, { paused: true, ended: true });
    act(() => {
      a.dispatchEvent(new Event("ended"));
    });
    expect(usePlayerStore.getState().index).toBe(1);
    expect(usePlayerStore.getState().isPlaying).toBe(true);
  });
});

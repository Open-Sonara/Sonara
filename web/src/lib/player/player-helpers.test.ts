import { afterEach, describe, expect, it, vi } from "vitest";
import { indexAfterMove, moveItem, shuffled } from "./queue";
import { registerMediaSessionHandlers, setMediaMetadata, setMediaPositionState } from "./media-session";
import { resolveShortcut } from "./shortcuts";
import type { Track } from "./types";

function keydown(key: string, target: Element = document.body, init: Partial<KeyboardEvent> = {}) {
  return {
    key,
    target,
    shiftKey: false,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    repeat: false,
    ...init,
  };
}

function el(html: string): Element {
  const host = document.createElement("div");
  host.innerHTML = html;
  document.body.appendChild(host);
  return host.querySelector("[data-target]") ?? host.firstElementChild!;
}

afterEach(() => {
  document.body.innerHTML = "";
});

describe("resolveShortcut", () => {
  it("maps the documented keys", () => {
    expect(resolveShortcut(keydown(" "))).toEqual({ type: "toggle" });
    expect(resolveShortcut(keydown("ArrowLeft"))).toEqual({ type: "seek", delta: -5 });
    expect(resolveShortcut(keydown("ArrowRight"))).toEqual({ type: "seek", delta: 5 });
    expect(resolveShortcut(keydown("ArrowLeft", document.body, { shiftKey: true }))).toEqual({ type: "previous" });
    expect(resolveShortcut(keydown("ArrowRight", document.body, { shiftKey: true }))).toEqual({ type: "next" });
    expect(resolveShortcut(keydown("m"))).toEqual({ type: "mute" });
    expect(resolveShortcut(keydown("M"))).toEqual({ type: "mute" });
    expect(resolveShortcut(keydown("k"))).toBeNull();
  });

  it("ignores keys while typing", () => {
    expect(resolveShortcut(keydown(" ", el("<input data-target />")))).toBeNull();
    expect(resolveShortcut(keydown("m", el("<textarea data-target></textarea>")))).toBeNull();
    expect(resolveShortcut(keydown("ArrowLeft", el("<div contenteditable='true' data-target></div>")))).toBeNull();
    expect(resolveShortcut(keydown("m", el("<select data-target><option>a</option></select>")))).toBeNull();
  });

  it("leaves Space to focused buttons and arrows to sliders and menus", () => {
    expect(resolveShortcut(keydown(" ", el("<button data-target>Go</button>")))).toBeNull();
    expect(resolveShortcut(keydown(" ", el("<a href='/x' data-target>x</a>")))).toBeNull();
    expect(resolveShortcut(keydown("ArrowRight", el("<span role='slider' data-target></span>")))).toBeNull();
    expect(resolveShortcut(keydown("ArrowRight", el("<div role='menu'><div role='menuitem' data-target></div></div>")))).toBeNull();
    // M still works on a focused button
    expect(resolveShortcut(keydown("m", el("<button data-target>Go</button>")))).toEqual({ type: "mute" });
  });

  it("ignores modifier combinations and auto-repeat for toggles", () => {
    expect(resolveShortcut(keydown(" ", document.body, { ctrlKey: true }))).toBeNull();
    expect(resolveShortcut(keydown("ArrowLeft", document.body, { metaKey: true }))).toBeNull();
    expect(resolveShortcut(keydown(" ", document.body, { repeat: true }))).toBeNull();
    expect(resolveShortcut(keydown("ArrowLeft", document.body, { repeat: true }))).toEqual({ type: "seek", delta: -5 });
  });
});

describe("queue helpers", () => {
  it("shuffled keeps all items and does not mutate the input", () => {
    const input = [1, 2, 3, 4, 5];
    const out = shuffled(input, () => 0.5);
    expect(input).toEqual([1, 2, 3, 4, 5]);
    expect([...out].sort()).toEqual([1, 2, 3, 4, 5]);
  });

  it("moveItem and indexAfterMove agree", () => {
    const items = ["a", "b", "c", "d"];
    for (let from = 0; from < 4; from += 1) {
      for (let to = 0; to < 4; to += 1) {
        for (let current = 0; current < 4; current += 1) {
          const moved = moveItem(items, from, to);
          expect(moved[indexAfterMove(current, from, to)]).toBe(items[current]);
        }
      }
    }
    expect(moveItem(items, 9, 0)).toEqual(items);
  });
});

describe("media session", () => {
  const track: Track = {
    id: "t1",
    title: "Night Drive",
    artists: [
      { id: "a1", name: "Kaito" },
      { id: "a2", name: "Mira" },
    ],
    album: { id: "al1", title: "Coastline" },
    duration_ms: 200_000,
    artwork_url: "/api/v1/artwork/1",
    stream_url: "/api/v1/tracks/t1/stream",
  };

  function installMediaSession() {
    const handlers = new Map<string, unknown>();
    const session = {
      metadata: null as unknown,
      playbackState: "none",
      setActionHandler: vi.fn((action: string, handler: unknown) => {
        if (action === "skipad") throw new Error("unsupported");
        handlers.set(action, handler);
      }),
      setPositionState: vi.fn(),
    };
    Object.defineProperty(navigator, "mediaSession", { value: session, configurable: true });
    class FakeMetadata {
      constructor(public init: Record<string, unknown>) {}
    }
    vi.stubGlobal("MediaMetadata", FakeMetadata);
    return { session, handlers };
  }

  afterEach(() => {
    vi.unstubAllGlobals();
    // @ts-expect-error cleanup of the test double
    delete navigator.mediaSession;
  });

  it("sets metadata from the track", () => {
    const { session } = installMediaSession();
    setMediaMetadata(track);
    expect((session.metadata as { init: Record<string, unknown> }).init).toMatchObject({
      title: "Night Drive",
      artist: "Kaito, Mira",
      album: "Coastline",
    });
    setMediaMetadata(null);
    expect(session.metadata).toBeNull();
  });

  it("registers handlers, skips unsupported actions and cleans up", () => {
    const { session, handlers } = installMediaSession();
    const play = vi.fn();
    const cleanup = registerMediaSessionHandlers({ play, skipad: vi.fn() });
    expect(handlers.get("play")).toBe(play);
    cleanup();
    expect(session.setActionHandler).toHaveBeenLastCalledWith("play", null);
  });

  it("keeps the seek actions everywhere but iPhone and iPad", () => {
    const { handlers } = installMediaSession();
    const seekforward = vi.fn();
    registerMediaSessionHandlers({ nexttrack: vi.fn(), seekforward }, { lockScreenTracks: false });
    expect(handlers.get("seekforward")).toBe(seekforward);
  });

  it("on iPhone and iPad leaves out the 10-second skips so the lock screen shows previous and next, and sets the handlers again when playback starts", () => {
    const { session, handlers } = installMediaSession();
    const next = vi.fn();
    const previous = vi.fn();
    const cleanup = registerMediaSessionHandlers(
      { nexttrack: next, previoustrack: previous, seekbackward: vi.fn(), seekforward: vi.fn(), seekto: vi.fn() },
      { lockScreenTracks: true },
    );
    expect(handlers.get("nexttrack")).toBe(next);
    expect(handlers.get("previoustrack")).toBe(previous);
    expect(handlers.get("seekto")).toBeTypeOf("function");
    expect(handlers.get("seekbackward")).toBeNull();
    expect(handlers.get("seekforward")).toBeNull();

    // iOS forgets handlers set before its audio became what's playing: a media element starting sets them again.
    handlers.clear();
    const audio = document.createElement("audio");
    document.body.appendChild(audio);
    audio.dispatchEvent(new Event("playing"));
    expect(handlers.get("nexttrack")).toBe(next);
    expect(handlers.get("seekforward")).toBeNull();

    cleanup();
    expect(handlers.get("nexttrack")).toBeNull();
    session.setActionHandler.mockClear();
    audio.dispatchEvent(new Event("playing"));
    expect(session.setActionHandler).not.toHaveBeenCalled();
  });

  it("clamps position state and skips unknown durations", () => {
    const { session } = installMediaSession();
    setMediaPositionState(0, 10);
    expect(session.setPositionState).not.toHaveBeenCalled();
    setMediaPositionState(100, 150);
    expect(session.setPositionState).toHaveBeenCalledWith({ duration: 100, position: 100, playbackRate: 1 });
  });

  it("is a no-op without the API", () => {
    expect(() => setMediaMetadata(track)).not.toThrow();
    expect(registerMediaSessionHandlers({ play: vi.fn() })).toBeTypeOf("function");
  });
});

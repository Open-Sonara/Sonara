import { describe, expect, it, vi } from "vitest";
import type { ReceiverSnapshot } from "../live/display-link";
import { CLOSE } from "../live/protocol";
import { vizCapabilities, vizSettingsAnswer, vizSettings } from "../fixtures";
import { accessWords, displayAccess } from "./access";
import { DISPLAY_KEY, defaultDisplay, loadDisplay, readDisplay, saveDisplay, suggestedName } from "./options";
import { displayStatus, type PictureFacts } from "./status";
import { createWakeKeeper, wakeSupport } from "./wake";

const ID = "6f1d0000-0000-4000-8000-000000000001";
const PHONE = "0b9c0000-0000-4000-8000-000000000002";

class Store {
  readonly values = new Map<string, string>();
  getItem = (key: string) => this.values.get(key) ?? null;
  setItem = (key: string, value: string) => void this.values.set(key, value);
}

describe("a display's options", () => {
  it("keeps what fits and puts back the rest", () => {
    const read = readDisplay({
      id: ID,
      name: "  Living   room  ",
      follow: PHONE,
      preset: "builtin:aurora",
      profile: "ultra",
      backend: "canvas2d",
      sync_offset_ms: 9000,
      keep_awake: true,
      ambient: { clock: true, dim: 3, shift: false, timeout_min: 15 },
      brightness: 0,
    });
    expect(read).toEqual({
      id: ID,
      name: "Living room",
      follow: PHONE,
      preset: "builtin:aurora",
      profile: "ultra",
      backend: "canvas2d",
      sync_offset_ms: 500,
      keep_awake: true,
      ambient: { clock: true, dim: 0.8, shift: false, timeout_min: 15 },
      brightness: 0.05,
    });
    const wrong = readDisplay({ id: "x", follow: "<script>", preset: "javascript:1", profile: "custom", backend: "webgpu", ambient: { timeout_min: 7 }, keep_awake: "yes" }, ID);
    expect(wrong).toEqual({ ...defaultDisplay(ID) });
    expect(readDisplay([1, 2])).toMatchObject({ name: "Display", follow: null });
  });

  it("gets an id at the first start and keeps it", () => {
    const store = new Store();
    const first = loadDisplay(store, "TV");
    expect(first.name).toBe("TV");
    expect(JSON.parse(store.values.get(DISPLAY_KEY)!)).toMatchObject({ id: first.id });
    expect(loadDisplay(store, "Other").id).toBe(first.id);
    saveDisplay({ ...first, name: "Kitchen" }, store);
    expect(loadDisplay(store)).toMatchObject({ id: first.id, name: "Kitchen" });
    store.values.set(DISPLAY_KEY, "{not json");
    expect(loadDisplay(store).id).not.toBe(first.id);
    expect(() => saveDisplay(first, { getItem: () => null, setItem: () => { throw new Error("full"); } })).not.toThrow();
  });

  it("names itself after what it runs on", () => {
    expect(suggestedName("Mozilla/5.0 (SMART-TV; Linux; Tizen 6.0) AppleWebKit/537.36")).toBe("TV");
    expect(suggestedName("Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Safari/604.1")).toBe("Tablet");
    expect(suggestedName("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0")).toBe("Firefox display");
    expect(suggestedName("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/127.0 Safari/537.36")).toBe("Display");
  });
});

describe("whether a screen may show the music", () => {
  const user = (...permissions: string[]) => ({ permissions });
  const all = user("library.stream", "visualizer.use");
  const facts = { user: all, settings: vizSettingsAnswer({ privacy: { displays: true, overlays: false, waveform_to_apps: false, usage: false } }), capabilities: vizCapabilities({ displays: true }) };

  it("asks the account, the server and the person in turn", () => {
    expect(displayAccess({ ...facts, user: undefined })).toBe("loading");
    expect(displayAccess({ ...facts, user: null })).toBe("signed_out");
    expect(displayAccess({ ...facts, user: user("visualizer.use") })).toBe("no_stream");
    expect(displayAccess({ ...facts, user: user("library.stream") })).toBe("no_use");
    expect(displayAccess({ ...facts, settings: undefined })).toBe("loading");
    expect(displayAccess({ ...facts, settings: undefined, settingsError: new Error("x") })).toBe("error");
    expect(displayAccess({ ...facts, settings: vizSettingsAnswer({}, false) })).toBe("off_server");
    expect(displayAccess({ ...facts, settings: vizSettingsAnswer({ enabled: false }) })).toBe("off_person");
    expect(displayAccess({ ...facts, settings: vizSettingsAnswer({ privacy: { ...vizSettings().privacy, displays: false } }) })).toBe("displays_person");
    expect(displayAccess({ ...facts, capabilities: vizCapabilities({ displays: false }) })).toBe("displays_server");
    expect(displayAccess(facts)).toBe("ok");
  });

  it("says what to do, and offers the server's settings only to those who can change them", () => {
    expect(accessWords("displays_server", true)).toMatchObject({ action: "server" });
    expect(accessWords("displays_server", false)).toMatchObject({ action: null, detail: "An administrator can switch them on." });
    expect(accessWords("signed_out", false).action).toBe("sign_in");
    expect(accessWords("displays_person", false).detail).toContain("Other screens may follow my player");
  });
});

describe("what a display says about its picture", () => {
  const snap = (over: Partial<ReceiverSnapshot> = {}): ReceiverSnapshot => ({
    link: "socket",
    code: null,
    reason: null,
    retryAt: null,
    following: null,
    session: { session: PHONE, name: "Phone", device_type: "phone", live: true },
    sessions: [],
    state: { track_id: "t", position: 1, duration: 100, playing: true, rate: 1, at: 0, basis: "measured", reason: null, mode: "view" },
    track: null,
    preset: null,
    palette: null,
    streams: [],
    denied: [],
    hz: 30,
    slowed: false,
    error: null,
    ...over,
  });
  const live: PictureFacts = { source: "remote", basis: "measured", because: null };
  const none: PictureFacts = { source: null, basis: "none", because: null };

  it("is live only with the player's own analysis", () => {
    expect(displayStatus(snap(), live, 0)).toMatchObject({ tone: "live", title: "Live from Phone" });
    expect(displayStatus(snap(), { source: "stored", basis: "stored", because: null }, 0)).toMatchObject({ tone: "stored", title: "Stored analysis" });
    expect(displayStatus(snap(), { source: "remote", basis: "stored", because: null }, 0).detail).toBe("Phone follows the song’s stored analysis, so this picture does too.");
    expect(displayStatus(snap({ state: { ...snap().state!, reason: "embed" } }), none, 0)).toMatchObject({ tone: "still", detail: "Phone: It plays an embedded video, whose sound can’t be analysed." });
  });

  it("waits for music, a player or the server, and says when it looks again", () => {
    expect(displayStatus(snap({ session: null }), none, 0).title).toBe("Waiting for music");
    expect(displayStatus(snap({ state: { ...snap().state!, playing: false } }), none, 0).title).toBe("Paused on Phone");
    expect(displayStatus(snap({ link: "waiting", code: CLOSE.OFF, retryAt: 30_000 }), none, 0)).toMatchObject({ title: "Displays are switched off", detail: expect.stringContaining("in 30 s") });
    expect(displayStatus(snap({ link: "waiting", code: CLOSE.TOO_MANY, retryAt: null }), none, 0).detail).toContain("in a moment");
    expect(displayStatus(snap({ link: "connecting" }), none, 0).title).toBe("Connecting…");
    expect(displayStatus(snap({ error: "unknown_session" }), none, 0).title).toBe("The chosen player isn’t there");
  });

  it("stays dark after being cut off, until somebody connects it again", () => {
    expect(displayStatus(snap({ link: "stopped", code: CLOSE.CUT_OFF }), none, 0)).toMatchObject({ action: "connect" });
    expect(displayStatus(snap({ link: "stopped", code: CLOSE.UNAUTHENTICATED }), none, 0)).toMatchObject({ title: "Signed out", action: "sign_in" });
    expect(displayStatus(snap({ link: "stopped", code: CLOSE.REPLACED }), none, 0).title).toBe("Opened somewhere else");
  });
});

describe("keeping the screen on", () => {
  function fakes() {
    let released = 0;
    const listeners = new Map<string, () => void>();
    const sentinels: { released: boolean; release(): Promise<void>; addEventListener(t: string, l: () => void): void; fire(): void }[] = [];
    const nav = {
      wakeLock: {
        request: vi.fn(async () => {
          let onRelease = () => undefined as void;
          const s = {
            released: false,
            release: async () => {
              s.released = true;
              released += 1;
              onRelease();
            },
            addEventListener: (_t: string, l: () => void) => void (onRelease = l),
            fire: () => {
              s.released = true;
              onRelease();
            },
          };
          sentinels.push(s);
          return s;
        }),
      },
    };
    const doc = {
      visibilityState: "visible" as DocumentVisibilityState,
      addEventListener: (t: string, l: () => void) => void listeners.set(t, l),
      removeEventListener: (t: string) => void listeners.delete(t),
    };
    return { nav, doc, sentinels, listeners, released: () => released };
  }
  const flush = async () => {
    for (let i = 0; i < 5; i += 1) await Promise.resolve();
  };

  it("needs https or the computer itself, and a browser that can", () => {
    expect(wakeSupport({ isSecureContext: false, navigator: {} })).toMatchObject({ ok: false, reason: expect.stringContaining("https") });
    expect(wakeSupport({ isSecureContext: true, navigator: {} })).toMatchObject({ ok: false });
    expect(wakeSupport({ isSecureContext: true, navigator: { wakeLock: { request: async () => ({}) as never } } })).toEqual({ ok: true });
  });

  it("holds it only while wanted, and asks again when the page comes back", async () => {
    const f = fakes();
    const held: boolean[] = [];
    const keeper = createWakeKeeper(f.nav as never, f.doc as never, (h) => held.push(h));
    keeper.want(true);
    await flush();
    expect(keeper.held()).toBe(true);
    // Hidden: the browser takes it back; visible again: it's asked for again.
    f.doc.visibilityState = "hidden";
    f.sentinels[0].fire();
    expect(keeper.held()).toBe(false);
    f.doc.visibilityState = "visible";
    f.listeners.get("visibilitychange")!();
    await flush();
    expect(f.nav.wakeLock.request).toHaveBeenCalledTimes(2);
    expect(keeper.held()).toBe(true);
    keeper.want(false);
    expect(keeper.held()).toBe(false);
    expect(f.released()).toBe(1);
    keeper.dispose();
    expect(f.listeners.size).toBe(0);
    expect(held.at(-1)).toBe(false);
  });

  it("lets go of a lock that came after it stopped wanting one", async () => {
    const f = fakes();
    const keeper = createWakeKeeper(f.nav as never, f.doc as never);
    keeper.want(true);
    keeper.want(false);
    await flush();
    expect(keeper.held()).toBe(false);
    expect(f.released()).toBe(1);
  });
});

import { describe, expect, it } from "vitest";
import type { SurfaceEvent } from "./handoff";
import { fileSurface, youtubeSurface } from "./surfaces";

/** Enough of a <video> element: settable time and mute, play/pause that fire their events like a browser. */
class FakeVideo extends EventTarget {
  currentTime = 0;
  duration = 200;
  paused = true;
  ended = false;
  error: MediaError | null = null;
  muted = true;
  volume = 1;
  playbackRate = 1;
  readyState = 0;
  videoWidth = 0;
  frameCallbacks: FrameRequestCallback[] = [];
  fire(name: string) {
    this.dispatchEvent(new Event(name));
  }
  play() {
    if (this.paused) {
      this.paused = false;
      this.fire("play");
    }
    return Promise.resolve();
  }
  pause() {
    if (!this.paused) {
      this.paused = true;
      this.fire("pause");
    }
  }
  setMuted(muted: boolean) {
    this.muted = muted;
    this.fire("volumechange");
  }
  requestVideoFrameCallback(cb: FrameRequestCallback) {
    this.frameCallbacks.push(cb);
    return this.frameCallbacks.length;
  }
  cancelVideoFrameCallback() {}
  presentFrame() {
    const callbacks = this.frameCallbacks;
    this.frameCallbacks = [];
    callbacks.forEach((cb) => cb(0));
  }
}

/** A FakeVideo whose `currentTime` setter fires seeking/seeked like a browser. */
function video() {
  const el = new FakeVideo();
  let time = 0;
  Object.defineProperty(el, "currentTime", {
    get: () => time,
    set: (value: number) => {
      time = value;
      el.fire("seeking");
      el.fire("seeked");
    },
  });
  return el;
}

function setup() {
  const el = video();
  const events: SurfaceEvent[] = [];
  const surface = fileSurface(el as unknown as HTMLVideoElement, (e) => events.push(e), () => 1000);
  return { el, events, surface };
}

describe("a <video> as a handoff surface", () => {
  it("tells the person's pause and play apart from the handoff's", () => {
    const { el, events, surface } = setup();
    el.play(); // autoplay
    surface.pause();
    expect(events).not.toContain("paused-by-person");
    el.play(); // the video's own play button
    expect(events).toContain("played-by-person");
    el.pause(); // its own pause button
    expect(events.filter((e) => e === "paused-by-person")).toHaveLength(1);
    surface.play();
    expect(events.filter((e) => e === "played-by-person")).toHaveLength(1);
  });

  it("doesn't take the end of the video for the person's pause", () => {
    const { el, events } = setup();
    el.play();
    el.ended = true;
    el.pause();
    el.fire("ended");
    expect(events).not.toContain("paused-by-person");
    expect(events).toContain("ended");
  });

  it("tells the person's seek apart from the handoff's", () => {
    const { el, events, surface } = setup();
    surface.seek(42);
    expect(el.currentTime).toBe(42);
    expect(events).toEqual(["seeked"]);
    el.currentTime = 80; // its own progress bar
    expect(events).toContain("seeked-by-person");
  });

  it("tells the person's unmute apart from the engine's", () => {
    const { el, events, surface } = setup();
    surface.output.setMuted(false);
    expect(el.muted).toBe(false);
    expect(events).toEqual([]);
    surface.output.setMuted(true);
    el.setMuted(false); // its own sound button
    expect(events).toEqual(["unmuted-by-person"]);
    el.setMuted(true);
    expect(events).toEqual(["unmuted-by-person", "muted-by-person"]);
  });

  it("reads its time once it has metadata, and counts the frames it shows", () => {
    const { el, surface } = setup();
    expect(surface.sample()).toBeNull();
    el.readyState = 1;
    el.videoWidth = 640;
    el.currentTime = 12.5;
    expect(surface.sample()).toEqual({ seconds: 12.5, at: 1000 });
    expect(surface.framesPresented()).toBe(0);
    el.presentFrame();
    el.presentFrame();
    expect(surface.framesPresented()).toBe(2);
    // An audio-only file shows no frames: its time alone tells.
    el.videoWidth = 0;
    expect(surface.framesPresented()).toBeNull();
  });

  it("passes on its own events and stops listening when disposed", () => {
    const { el, events, surface } = setup();
    for (const name of ["loadedmetadata", "playing", "waiting", "timeupdate"]) el.fire(name);
    expect(events).toEqual(["metadata", "playing", "waiting", "time"]);
    surface.dispose();
    el.fire("playing");
    expect(events).toHaveLength(4);
  });

  it("nudges its speed and sets its volume", () => {
    const { el, surface } = setup();
    surface.setRate?.(0.95);
    expect(el.playbackRate).toBe(0.95);
    surface.output.setVolume(0.4);
    expect(el.volume).toBe(0.4);
  });
});

describe("YouTube's player as a handoff surface", () => {
  function yt() {
    const sent: { func: string; args: unknown[] }[] = [];
    const events: SurfaceEvent[] = [];
    let now = 0;
    const surface = youtubeSurface(
      (message) => sent.push(JSON.parse(message)),
      (e) => events.push(e),
      () => now,
    );
    return { sent, events, surface, advance: (ms: number) => (now += ms) };
  }

  it("sends commands through the postMessage API, without repeating itself", () => {
    const { sent, surface } = yt();
    surface.output.setMuted(true); // it started muted by its address
    surface.output.setVolume(0);
    surface.output.setVolume(0);
    surface.output.setMuted(false);
    surface.output.setVolume(0.5);
    surface.seek(30);
    surface.play();
    surface.pause();
    expect(sent.map((m) => [m.func, m.args])).toEqual([
      ["setVolume", [0]],
      ["unMute", []],
      ["setVolume", [50]],
      ["seekTo", [30, true]],
      ["playVideo", []],
      ["pauseVideo", []],
    ]);
    expect(sent[0]).toMatchObject({ event: "command", channel: "widget" });
  });

  it("turns its state changes into events, telling the person's pause from the handoff's", () => {
    const { events, surface } = yt();
    surface.receive({ event: "onStateChange", info: 3 });
    surface.receive({ event: "onStateChange", info: 1 });
    expect(surface.paused()).toBe(false);
    surface.pause();
    surface.receive({ event: "onStateChange", info: 2 });
    expect(events).toEqual(["waiting", "playing"]);
    surface.receive({ event: "onStateChange", info: 1 }); // YouTube's own play button
    surface.receive({ event: "onStateChange", info: 2 }); // its own pause button
    surface.receive({ event: "onStateChange", info: 0 });
    expect(events).toEqual(["waiting", "playing", "played-by-person", "playing", "paused-by-person", "ended"]);
  });

  it("reads its reported time and length", () => {
    const { events, surface, advance } = yt();
    expect(surface.sample()).toBeNull();
    advance(500);
    surface.receive({ event: "infoDelivery", info: { currentTime: 12.25, duration: 215, playerState: 1 } });
    expect(surface.sample()).toEqual({ seconds: 12.25, at: 500 });
    expect(surface.duration()).toBe(215);
    expect(events).toEqual(["playing", "time"]);
    surface.receive("not an object");
    surface.receive({ event: "infoDelivery", info: { currentTime: "soon" } });
    expect(surface.sample()).toEqual({ seconds: 12.25, at: 500 });
  });

  it("notices the person's own unmute and seek", () => {
    const { events, surface, advance } = yt();
    advance(3000);
    surface.receive({ event: "infoDelivery", info: { currentTime: 10, playerState: 1, muted: true } });
    surface.receive({ event: "infoDelivery", info: { muted: false } });
    expect(events).toContain("unmuted-by-person");
    advance(250);
    surface.receive({ event: "infoDelivery", info: { currentTime: 90 } });
    expect(events).toContain("seeked-by-person");
  });

  it("says whether it's audible once asked to unmute", () => {
    const { surface, advance } = yt();
    expect(surface.audible?.()).toBeNull();
    surface.output.setMuted(false);
    expect(surface.audible?.()).toBeNull();
    advance(500);
    surface.receive({ event: "infoDelivery", info: { muted: true } });
    expect(surface.audible?.()).toBe(false);
    surface.receive({ event: "infoDelivery", info: { muted: false } });
    expect(surface.audible?.()).toBe(true);
  });
});

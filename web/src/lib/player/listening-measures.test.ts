import { describe, expect, it, vi } from "vitest";
import type { PlaybackEventRequest, PlaybackEventResponse } from "@/lib/api/types";
import { addSpan, coveredSeconds, ListeningReporter, originalFields, type CutOffPlay, type PlayDetails } from "./listening-reporter";

/** Phase 43: what a report says about a play, for servers that understand it (`features.playback_events` 2). */

const HOUR = 3_600_000;

function setup({ version = 2, answer = {}, details = {} }: { version?: number; answer?: Partial<PlaybackEventResponse>; details?: PlayDetails } = {}) {
  let now = Date.parse("2026-11-27T20:00:00Z");
  const sent: PlaybackEventRequest[] = [];
  let remembered: CutOffPlay | null = null;
  let n = 0;
  const reporter = new ListeningReporter({
    send: vi.fn(async (body: PlaybackEventRequest) => {
      sent.push(body);
      return { recorded: true, counted: false, completed: false, skipped: false, ...answer };
    }),
    now: () => now,
    uuid: () => `evt-${++n}`,
    version: () => version,
    describe: () => ({ client: "web", device_id: null, offline: false, shuffle: false, repeat_mode: "off", ...details }),
    memory: { load: () => remembered, save: (play) => void (remembered = play) },
  });
  /** `seconds` at the clock of playback from `from` (seconds in the song), with an update every `tick` ms. */
  const play = (from: number, seconds: number, { speed = 1, tick = 250 } = {}) => {
    const steps = Math.round((seconds * 1000) / tick);
    for (let i = 1; i <= steps; i += 1) {
      now += tick;
      reporter.progress(from + (i * tick * speed) / 1000);
    }
    return from + seconds * speed;
  };
  return { reporter, sent, play, wait: (ms: number) => void (now += ms), last: () => sent[sent.length - 1], memory: () => remembered };
}

describe("what a play says about itself", () => {
  it("tells the time heard, the time it took, the parts and where it was played", () => {
    const { reporter, play, last } = setup({ details: { device_id: "d1", offline: true, shuffle: true, repeat_mode: "all" } });
    reporter.start("t1", 0, null, { source: { kind: "mix", ref: "daily-1" } });
    play(0, 40);
    reporter.finish();
    expect(last()).toEqual({
      client_event_id: "evt-1",
      track_id: "t1",
      started_at: "2026-11-27T20:00:00.000Z",
      client_time: "2026-11-27T20:00:40.000Z",
      ended_at: "2026-11-27T20:00:40.000Z",
      played_ms: 40_000,
      wall_ms: 40_000,
      covered_ms: 40_000,
      start_position_ms: 0,
      end_position_ms: 40_000,
      speed: 1,
      pauses: 0,
      seeks: 0,
      final: true,
      context: null,
      schema_version: 2,
      client: "web",
      device_id: "d1",
      offline: true,
      shuffle: true,
      repeat_mode: "all",
      source_kind: "mix",
      source_ref: "daily-1",
    });
  });

  it("sends older servers only what they know: they refuse a report with other fields", () => {
    const { reporter, play, sent } = setup({ version: 1 });
    reporter.start("t1", 0, null, { source: { kind: "mix" } });
    play(0, 20);
    reporter.finish();
    for (const body of sent) {
      expect(Object.keys(body).sort()).toEqual(["client_event_id", "context", "final", "played_ms", "started_at", "track_id"]);
      expect(originalFields({ ...body, wall_ms: 5, client_time: "x" })).toEqual(body);
    }
  });

  it("doesn't count a pause", () => {
    const { reporter, play, wait, last } = setup();
    reporter.start("t1", 0);
    play(0, 10);
    reporter.pause(10.1); // a tenth of a second after the last update
    wait(HOUR);
    reporter.resync(10.1);
    play(10.1, 5);
    reporter.finish();
    expect(last()).toMatchObject({ played_ms: 15_100, wall_ms: 15_100, covered_ms: 15_100, pauses: 1 });
  });

  it("doesn't count buffering", () => {
    const { reporter, play, wait, last } = setup();
    reporter.start("t1", 0);
    play(0, 10);
    wait(8_000); // "waiting": no updates until it plays again
    reporter.resync(10);
    play(10, 10);
    reporter.finish();
    expect(last()).toMatchObject({ played_ms: 20_000, wall_ms: 20_000, covered_ms: 20_000, pauses: 0 });
    expect(Date.parse(last().ended_at!) - Date.parse(last().started_at)).toBe(28_000);
  });

  it("doesn't count what a seek forward jumps over", () => {
    const { reporter, play, last } = setup();
    reporter.start("t1", 0);
    play(0, 10);
    reporter.seek();
    reporter.progress(120); // the browser's update at the new place, before "seeked"
    reporter.resync(120);
    play(120, 10);
    reporter.finish();
    expect(last()).toMatchObject({ played_ms: 20_000, covered_ms: 20_000, start_position_ms: 0, end_position_ms: 130_000, seeks: 1 });
  });

  it("counts a part heard again as time, not as more of the song", () => {
    const { reporter, play, last } = setup();
    reporter.start("t1", 0);
    play(0, 60);
    reporter.seek();
    reporter.resync(30);
    play(30, 60);
    reporter.finish();
    expect(last()).toMatchObject({ played_ms: 120_000, covered_ms: 90_000, end_position_ms: 90_000, seeks: 1 });
  });

  it("takes seeks in quick succession as one", () => {
    const { reporter, play, wait, last } = setup();
    reporter.start("t1", 0);
    play(0, 5);
    for (let i = 0; i < 6; i += 1) {
      reporter.seek();
      wait(200);
    }
    wait(2_000);
    reporter.seek();
    reporter.finish();
    expect(last().seeks).toBe(2);
  });

  it("knows the speed, also when it changes in the middle", () => {
    const { reporter, play, last } = setup();
    reporter.start("t1", 0, null, { speed: 2 });
    play(0, 30, { speed: 2 });
    expect(reporter.playedMs).toBe(60_000);
    reporter.rate(0.5, 60);
    play(60, 30, { speed: 0.5 });
    reporter.finish();
    expect(last()).toMatchObject({ played_ms: 75_000, wall_ms: 60_000, covered_ms: 75_000, speed: 1.25 });
  });

  it("counts on in a hidden tab, where updates come seconds apart", () => {
    const { reporter, play, last, sent } = setup();
    reporter.start("t1", 0);
    play(0, 60, { tick: 5_000 });
    play(60, 60, { tick: 20_000 });
    reporter.finish();
    expect(last()).toMatchObject({ played_ms: 120_000, covered_ms: 120_000 });
    expect(sent.length).toBeGreaterThan(4);
  });

  it("says where it is when the page is hidden, once", () => {
    const { reporter, play, sent } = setup();
    reporter.start("t1", 0);
    play(0, 3);
    reporter.flush({ keepalive: true });
    reporter.flush({ keepalive: true });
    expect(sent).toHaveLength(1);
    expect(sent[0]).toMatchObject({ final: false, played_ms: 3_000 });
  });

  it("goes on when the history is off but the person's services get their plays", async () => {
    const { reporter, play, last, sent } = setup({ answer: { recorded: false, reason: "shared" } });
    reporter.start("t1", 0);
    play(0, 16);
    await Promise.resolve();
    await Promise.resolve();
    reporter.finish();
    expect(sent).toHaveLength(2);
    expect(last().final).toBe(true);
  });
});

describe("a song fading into the next", () => {
  it("tells the part under the next song as that, not as listening time", () => {
    const { reporter, play, last, sent } = setup();
    reporter.start("t1", 0);
    play(0, 50);
    reporter.fade(50);
    expect(sent.filter((b) => b.final)).toHaveLength(0);
    reporter.start("t2", 0);
    play(0, 10);
    reporter.fadeProgress(60);
    reporter.endFade();
    expect(last()).toMatchObject({ track_id: "t1", final: true, played_ms: 50_000, covered_ms: 50_000, crossfade_ms: 10_000, ended_at: "2026-11-27T20:00:50.000Z" });
    reporter.finish();
    expect(last()).toMatchObject({ track_id: "t2", played_ms: 10_000 });
    expect(last()).not.toHaveProperty("crossfade_ms");
  });

  it("goes on with the song when the listener goes back to it", () => {
    const { reporter, play, last, sent } = setup();
    reporter.start("t1", 0);
    play(0, 50);
    reporter.fade(50);
    reporter.start("t2", 0);
    play(0, 2);
    expect(reporter.resumeFade("t1", 52)).toBe(true);
    expect(last()).toMatchObject({ track_id: "t2", final: true, played_ms: 2_000 });
    play(52, 8);
    reporter.finish();
    expect(last()).toMatchObject({ client_event_id: "evt-1", played_ms: 60_000, covered_ms: 60_000 });
    expect(sent.filter((b) => b.final)).toHaveLength(2);
    expect(reporter.resumeFade("t1", 0)).toBe(false);
  });
});

describe("a play that was cut off", () => {
  it("goes on after a reload", () => {
    const { reporter, play, wait, last, memory } = setup();
    reporter.start("t1", 0);
    play(0, 30);
    reporter.finish({ keepalive: true, cutOff: true });
    expect(last()).toMatchObject({ client_event_id: "evt-1", final: true, interrupted: true });
    wait(60_000);
    reporter.start("t1", 25); // where the player was saved last
    expect(memory()).toBeNull();
    play(25, 10);
    reporter.finish();
    expect(last()).toMatchObject({ client_event_id: "evt-2", continues: "evt-1", start_position_ms: 25_000, played_ms: 10_000 });
    expect(last()).not.toHaveProperty("interrupted");
  });

  it("is over when something else plays, when the song starts over, or a day later", () => {
    for (const [track, position, pause] of [["t2", 30, 0], ["t1", 0, 0], ["t1", 60, 0], ["t1", 30, 25 * HOUR]] as const) {
      const { reporter, play, wait, last } = setup();
      reporter.start("t1", 0);
      play(0, 30);
      reporter.finish({ cutOff: true });
      wait(pause);
      reporter.start(track, position);
      play(position, 5);
      reporter.finish();
      expect(last()).not.toHaveProperty("continues");
    }
  });

  it("still goes on when the page is reloaded twice before anything plays", () => {
    const { reporter, play, last } = setup();
    reporter.start("t1", 0);
    play(0, 30);
    reporter.finish({ cutOff: true });
    reporter.start("t1", 30);
    reporter.finish({ cutOff: true });
    reporter.start("t1", 30);
    play(30, 5);
    reporter.finish();
    expect(last()).toMatchObject({ client_event_id: "evt-3", continues: "evt-1" });
  });

  it("goes on with the play of another device that hands over", () => {
    const { reporter, play, last } = setup();
    reporter.expect({ id: "theirs", trackId: "t1", position: 90 });
    reporter.start("t1", 90);
    play(90, 5);
    reporter.finish();
    expect(last().continues).toBe("theirs");
    reporter.start("t1", 90);
    play(90, 5);
    reporter.finish();
    expect(last()).not.toHaveProperty("continues");
  });
});

describe("the parts heard", () => {
  it("are joined where they touch", () => {
    const spans: [number, number][] = [];
    addSpan(spans, 10, 20);
    addSpan(spans, 30, 40);
    addSpan(spans, 0, 5);
    expect(spans).toEqual([[0, 5], [10, 20], [30, 40]]);
    addSpan(spans, 5, 10);
    expect(spans).toEqual([[0, 20], [30, 40]]);
    addSpan(spans, 12, 35);
    expect(spans).toEqual([[0, 40]]);
    expect(coveredSeconds(spans)).toBe(40);
  });

  it("stay few when someone scrubs on and on", () => {
    const spans: [number, number][] = [];
    for (let i = 0; i < 1000; i += 1) addSpan(spans, i * 10, i * 10 + 1);
    expect(spans.length).toBeLessThanOrEqual(200);
    expect(coveredSeconds(spans)).toBeLessThanOrEqual(10_000);
  });
});

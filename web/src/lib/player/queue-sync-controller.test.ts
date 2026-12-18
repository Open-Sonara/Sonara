import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ApiTrack, PatchQueueRequest, PlaybackQueue, PutQueueRequest, RepeatModeApi } from "@/lib/api/types";
import { ApiError } from "@/lib/api/errors";
import type { Track } from "@/lib/player/types";
import { initialPlayerData, selectCurrentEntry, usePlayerStore } from "@/stores/player-store";

vi.mock("@/lib/api/endpoints", () => ({ playbackApi: { queue: vi.fn(), putQueue: vi.fn(), patchQueue: vi.fn() } }));

import { playbackApi } from "@/lib/api/endpoints";
import { setReportingSession } from "./play-reporting";
import { POSITION_SAVE_INTERVAL_MS, QUEUE_SYNC_DEBOUNCE_MS, QueueSyncController, reloadServerQueue } from "./queue-sync-controller";

/**
 * The server's remembered queue is shared by every device of an account. These tests play one device against a fake
 * server; "another device" is a write to that server. What they hold: a device that plays keeps playing (a conflict
 * never pauses it or reloads its song), and opening Sonara (or following another device) never writes this browser's
 * copy of the queue over the one the playing device uses.
 */

interface FakeServer {
  trackIds: string[];
  index: number;
  positionMs: number;
  shuffle: boolean;
  repeat: RepeatModeApi;
  version: number;
}

let server: FakeServer;

const apiTrack = (id: string): ApiTrack => ({
  id,
  title: `Song ${id}`,
  artists: [{ id: "a1", name: "Kaito" }],
  album: null,
  album_artist: null,
  duration_ms: 200_000,
  track_number: null,
  disc_number: null,
  year: null,
  explicit: null,
  version_tags: [],
  artwork_url: null,
  stream_url: `/api/v1/tracks/${id}/stream`,
  added_at: "2026-12-01T10:00:00Z",
  format: null,
});

const track = (id: string): Track => ({
  id,
  title: `Song ${id}`,
  artists: [{ id: "a1", name: "Kaito" }],
  album: null,
  duration_ms: 200_000,
  artwork_url: null,
  stream_url: `/api/v1/tracks/${id}/stream`,
});

const queueOut = (): PlaybackQueue => ({
  tracks: server.trackIds.map(apiTrack),
  current_index: server.index,
  position_ms: server.positionMs,
  shuffle: server.shuffle,
  repeat_mode: server.repeat,
  context: null,
  version: server.version,
  updated_at: "2026-12-04T10:00:00Z",
});

const conflict = () => new ApiError({ status: 409, code: "conflict", message: "The queue changed on another device." });

/** Another device of the account replaces the remembered queue. */
function anotherDevicePuts(trackIds: string[], index: number) {
  server = { ...server, trackIds, index, positionMs: 0, version: server.version + 1 };
}

const put = vi.mocked(playbackApi.putQueue);
const patch = vi.mocked(playbackApi.patchQueue);
const ids = () => usePlayerStore.getState().queue.map((e) => e.track.id);
/** Lets pending promises (the controller's request chain) settle. */
const settle = async () => {
  for (let i = 0; i < 10; i += 1) await Promise.resolve();
};
const advance = async (ms: number) => {
  await vi.advanceTimersByTimeAsync(ms);
  await settle();
};

let controller: QueueSyncController | null = null;
async function startController() {
  controller = new QueueSyncController();
  await controller.start();
  await settle();
}

beforeEach(async () => {
  vi.useFakeTimers();
  window.localStorage.clear();
  await usePlayerStore.persist.rehydrate();
  usePlayerStore.setState({ ...initialPlayerData });
  server = { trackIds: [], index: 0, positionMs: 0, shuffle: false, repeat: "off", version: 1 };
  vi.mocked(playbackApi.queue).mockImplementation(async () => queueOut());
  put.mockImplementation(async (body: PutQueueRequest) => {
    if (body.expected_version !== undefined && body.expected_version !== server.version) throw conflict();
    server = {
      trackIds: body.track_ids,
      index: body.current_index,
      positionMs: body.position_ms,
      shuffle: body.shuffle,
      repeat: body.repeat_mode,
      version: server.version + 1,
    };
    return queueOut();
  });
  patch.mockImplementation(async (body: PatchQueueRequest) => {
    if (body.expected_version !== undefined && body.expected_version !== server.version) throw conflict();
    const fields: PatchQueueRequest = { ...body };
    delete fields.expected_version;
    if (fields.current_index !== undefined) server.index = fields.current_index;
    if (fields.position_ms !== undefined) server.positionMs = fields.position_ms;
    if (fields.shuffle !== undefined) server.shuffle = fields.shuffle;
    if (fields.repeat_mode !== undefined) server.repeat = fields.repeat_mode;
    // Saving only the position isn't a change to the queue (as on the real server).
    if (Object.keys(fields).some((k) => k !== "position_ms")) server.version += 1;
    return queueOut();
  });
});

afterEach(() => {
  controller?.stop();
  controller = null;
  vi.clearAllMocks();
  vi.useRealTimers();
});

describe("a device that is playing keeps playing", () => {
  it("takes another device's change to the queue without pausing or reloading the song", async () => {
    server = { ...server, trackIds: ["a", "b", "c"], index: 1, version: 5 };
    usePlayerStore.getState().setQueue([track("a"), track("b"), track("c")], 1, { autoplay: true });
    usePlayerStore.getState().setProgress(42);
    const playing = selectCurrentEntry(usePlayerStore.getState());
    await startController();

    // Another device adds songs around the one playing here: the version moves on.
    anotherDevicePuts(["x", "b", "y", "z"], 0);
    // The periodic position save now conflicts.
    await advance(POSITION_SAVE_INTERVAL_MS);
    expect(patch).toHaveBeenCalledWith(expect.objectContaining({ position_ms: 42_000, expected_version: 5 }), expect.anything());

    const state = usePlayerStore.getState();
    expect(state.isPlaying).toBe(true);
    // The very same queue entry: the engine doesn't load the song again.
    expect(selectCurrentEntry(state)).toBe(playing);
    expect(state.currentTime).toBe(42);
    expect(ids()).toEqual(["x", "b", "y", "z"]);
    expect(state.index).toBe(1);

    // The server then learns which song plays here.
    await advance(QUEUE_SYNC_DEBOUNCE_MS);
    expect(server.index).toBe(1);
    expect(server.trackIds).toEqual(["x", "b", "y", "z"]);
  });

  it("keeps its own queue, and saves it, when the server's no longer has the song playing here", async () => {
    server = { ...server, trackIds: ["a", "b", "c"], index: 1, version: 5 };
    usePlayerStore.getState().setQueue([track("a"), track("b"), track("c")], 1, { autoplay: true });
    const playing = selectCurrentEntry(usePlayerStore.getState());
    await startController();

    anotherDevicePuts(["p", "q"], 1);
    await advance(POSITION_SAVE_INTERVAL_MS);

    const state = usePlayerStore.getState();
    expect(state.isPlaying).toBe(true);
    expect(selectCurrentEntry(state)).toBe(playing);
    expect(ids()).toEqual(["a", "b", "c"]);

    await advance(QUEUE_SYNC_DEBOUNCE_MS);
    expect(server.trackIds).toEqual(["a", "b", "c"]);
    expect(server.index).toBe(1);
  });

  it("still takes the server's queue on a conflict while paused", async () => {
    server = { ...server, trackIds: ["a", "b", "c"], index: 0, version: 5 };
    usePlayerStore.getState().setQueue([track("a"), track("b"), track("c")], 0, { autoplay: false });
    await startController();

    anotherDevicePuts(["p", "q"], 1);
    // A change made here conflicts: paused, nothing is interrupted by taking the other device's queue.
    usePlayerStore.getState().toggleShuffle();
    await advance(QUEUE_SYNC_DEBOUNCE_MS);

    expect(ids()).toEqual(["p", "q"]);
    expect(usePlayerStore.getState().index).toBe(1);
    expect(usePlayerStore.getState().isPlaying).toBe(false);
  });

  it("saves the new song's position with the index when the song changes", async () => {
    server = { ...server, trackIds: ["a", "b", "c"], index: 0, positionMs: 180_000, version: 5 };
    usePlayerStore.getState().setQueue([track("a"), track("b"), track("c")], 0, { autoplay: true });
    await startController();

    usePlayerStore.getState().handleEnded();
    usePlayerStore.getState().setProgress(0.6);
    await advance(QUEUE_SYNC_DEBOUNCE_MS);

    expect(patch).toHaveBeenCalledWith(expect.objectContaining({ current_index: 1, position_ms: 600 }), expect.anything());
    // Another device restoring now gets the new song from its start, not the last song's position.
    expect(server.positionMs).toBe(600);
  });
});

describe("opening Sonara or following another device never writes over the queue", () => {
  it("takes the server's queue over an older copy in this browser, and writes nothing", async () => {
    // What the desktop app plays now.
    server = { ...server, trackIds: ["a", "b", "c"], index: 2, positionMs: 42_000, version: 7 };
    // This browser's copy, from the last time it played.
    usePlayerStore.setState({ ...initialPlayerData });
    usePlayerStore.getState().restoreQueue([track("old1"), track("old2")], 1, { positionSeconds: 90, shuffle: false, repeat: "off", context: null });
    await startController();

    // Opening Sonara refreshes the queued songs' details (QueueFreshness) and the radio may extend the queue: neither
    // may push this browser's copy to the server.
    usePlayerStore.getState().updateTracks([
      { ...track("old1"), title: "Renamed" },
      { ...track("a"), title: "Renamed" },
    ]);
    await advance(QUEUE_SYNC_DEBOUNCE_MS * 3);

    expect(put).not.toHaveBeenCalled();
    expect(patch).not.toHaveBeenCalled();
    expect(server.version).toBe(7);
    const state = usePlayerStore.getState();
    expect(ids()).toEqual(["a", "b", "c"]);
    expect(state.index).toBe(2);
    expect(state.currentTime).toBe(42);
    expect(state.isPlaying).toBe(false);
  });

  it("keeps a copy that already matches the server as it is", async () => {
    server = { ...server, trackIds: ["a", "b"], index: 1, version: 3 };
    usePlayerStore.getState().restoreQueue([track("a"), track("b")], 1, { positionSeconds: 12, shuffle: false, repeat: "off", context: null });
    const entry = selectCurrentEntry(usePlayerStore.getState());
    await startController();

    expect(selectCurrentEntry(usePlayerStore.getState())).toBe(entry);
    expect(usePlayerStore.getState().currentTime).toBe(12);
  });

  it("puts a queue made here while the server had none", async () => {
    usePlayerStore.getState().restoreQueue([track("a"), track("b")], 0, { positionSeconds: 0, shuffle: false, repeat: "off", context: null });
    await startController();
    usePlayerStore.getState().addToQueue(track("c"));
    await advance(QUEUE_SYNC_DEBOUNCE_MS);
    expect(server.trackIds).toEqual(["a", "b", "c"]);
  });

  it("doesn't write back the queue it loaded to follow another device's song", async () => {
    // The playing device is on "c"; the server's index still says "a" (its index save is on the way).
    server = { ...server, trackIds: ["a", "b", "c"], index: 0, version: 4 };
    await startController();

    await reloadServerQueue({ trackId: "c" });
    await advance(QUEUE_SYNC_DEBOUNCE_MS * 3);

    expect(usePlayerStore.getState().index).toBe(2);
    expect(patch).not.toHaveBeenCalled();
    expect(put).not.toHaveBeenCalled();
    expect(server.version).toBe(4);
  });

  it("keeps what put the tracks there, with servers that know it (Phase 43)", async () => {
    const sources = () => usePlayerStore.getState().queue.map((e) => e.source?.kind ?? null);
    server = { ...server, trackIds: ["a", "b"], index: 0, version: 4 };
    vi.mocked(playbackApi.queue).mockImplementation(async () => ({ ...queueOut(), sources: server.trackIds.map((id) => (id === "b" ? "autoplay" : "context")) }));
    setReportingSession({ account: "me", version: 2 });
    try {
      await startController();
      expect(sources()).toEqual([null, "autoplay"]);
      usePlayerStore.getState().addToQueue([track("c")], { kind: "autoplay" });
      await advance(QUEUE_SYNC_DEBOUNCE_MS);
      expect(put.mock.lastCall![0].sources).toEqual(["context", "autoplay", "autoplay"]);

      // Playback moves here: the other device said what started its song.
      await reloadServerQueue({ trackId: "a", positionMs: 5_000, claim: true, source: { kind: "radio", ref: "track:a" } });
      expect(selectCurrentEntry(usePlayerStore.getState())?.source).toEqual({ kind: "radio", ref: "track:a" });

      setReportingSession({ version: 1 });
      usePlayerStore.getState().addToQueue([track("d")], { kind: "autoplay" });
      await advance(QUEUE_SYNC_DEBOUNCE_MS);
      expect(put.mock.lastCall![0]).not.toHaveProperty("sources");
    } finally {
      setReportingSession({ account: null, version: 1 });
    }
  });

  it("does save the index when playback moves here (a transfer)", async () => {
    server = { ...server, trackIds: ["a", "b", "c"], index: 0, version: 4 };
    await startController();

    await reloadServerQueue({ trackId: "c", positionMs: 5_000, claim: true });
    await advance(QUEUE_SYNC_DEBOUNCE_MS);

    expect(server.index).toBe(2);
  });
});

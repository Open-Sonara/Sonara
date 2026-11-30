import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { TrackEq } from "@/lib/api/types";

const api = vi.hoisted(() => ({
  lookupTrackEqs: vi.fn(),
  putTrackEq: vi.fn(),
  removeTrackEq: vi.fn(),
}));
vi.mock("@/lib/api/endpoints", () => ({ eqApi: api }));

import {
  TRACK_EQ_RETRY_MS,
  TRACK_EQ_SAVE_DELAY_MS,
  TRACK_EQ_TTL_MS,
  editTrackEq,
  removeTrackEq,
  requestTrackEqs,
  resetTrackEqs,
  setTrackEqEnabled,
  trackEqFor,
  trackEqSavePending,
  useTrackEqStore,
} from "./track-eq";

const eq = (trackId: string, mode: TrackEq["mode"] = "layer"): TrackEq => ({ track_id: trackId, mode, bands: [], preamp_db: 0, updated_at: "2026-11-30T12:00:00Z" });
// Timers set while fake timers run start a millisecond later.
const settle = async () => {
  await vi.advanceTimersByTimeAsync(1);
  await vi.advanceTimersByTimeAsync(1);
};

beforeEach(() => {
  vi.useFakeTimers();
  resetTrackEqs();
  setTrackEqEnabled(true);
  api.lookupTrackEqs.mockReset();
  api.putTrackEq.mockReset();
  api.removeTrackEq.mockReset();
});
afterEach(() => {
  vi.useRealTimers();
});

describe("songs' own EQs", () => {
  it("asks about the current and the next song in one request, and remembers songs without one", async () => {
    api.lookupTrackEqs.mockResolvedValue({ items: [eq("a")] });
    requestTrackEqs(["a", "b"]);
    requestTrackEqs(["b", null, undefined]);
    await settle();
    expect(api.lookupTrackEqs).toHaveBeenCalledTimes(1);
    expect(api.lookupTrackEqs).toHaveBeenCalledWith(["a", "b"]);
    expect(trackEqFor("a")).toEqual(eq("a"));
    expect(trackEqFor("b")).toBeNull();
    expect(trackEqFor("c")).toBeUndefined();

    // Asked again only after a while (another device may have changed it), or when the editor forces it.
    requestTrackEqs(["a", "b"]);
    await settle();
    expect(api.lookupTrackEqs).toHaveBeenCalledTimes(1);
    vi.setSystemTime(Date.now() + TRACK_EQ_TTL_MS + 1);
    requestTrackEqs(["a"]);
    requestTrackEqs(["b"], { force: true });
    await settle();
    expect(api.lookupTrackEqs).toHaveBeenCalledTimes(2);
    expect(api.lookupTrackEqs).toHaveBeenLastCalledWith(["a", "b"]);
  });

  it("plays with the default when the API can't be reached, and backs off before asking again", async () => {
    api.lookupTrackEqs.mockRejectedValue(new Error("offline"));
    requestTrackEqs(["a"]);
    await settle();
    expect(trackEqFor("a")).toBeUndefined();
    expect(useTrackEqStore.getState().failed).toEqual({ a: true });
    requestTrackEqs(["a"]);
    await settle();
    expect(api.lookupTrackEqs).toHaveBeenCalledTimes(1);
    vi.setSystemTime(Date.now() + TRACK_EQ_RETRY_MS + 1);
    api.lookupTrackEqs.mockResolvedValue({ items: [] });
    requestTrackEqs(["a"]);
    await settle();
    expect(api.lookupTrackEqs).toHaveBeenCalledTimes(2);
    expect(trackEqFor("a")).toBeNull();
    expect(useTrackEqStore.getState().failed).toEqual({});
  });

  it("asks nothing while nobody is signed in, and asks once someone is", async () => {
    setTrackEqEnabled(false);
    api.lookupTrackEqs.mockResolvedValue({ items: [eq("a")] });
    requestTrackEqs(["a"]);
    await settle();
    expect(api.lookupTrackEqs).not.toHaveBeenCalled();
    setTrackEqEnabled(true);
    await settle();
    expect(api.lookupTrackEqs).toHaveBeenCalledWith(["a"]);
    expect(trackEqFor("a")).toEqual(eq("a"));
  });

  it("splits long lists into requests of 50", async () => {
    api.lookupTrackEqs.mockResolvedValue({ items: [] });
    requestTrackEqs(Array.from({ length: 70 }, (_, i) => `t${i}`));
    await settle();
    await settle();
    expect(api.lookupTrackEqs.mock.calls.map(([ids]) => ids.length)).toEqual([50, 20]);
  });

  it("plays edits at once and saves after the last one", async () => {
    api.putTrackEq.mockImplementation(async (trackId: string, body: object) => ({ ...eq(trackId), ...body, updated_at: "2026-11-30T12:05:00Z" }));
    editTrackEq("a", { mode: "replace", bands: [], preamp_db: -1 });
    editTrackEq("a", { mode: "replace", bands: [], preamp_db: -2 });
    expect(trackEqFor("a")).toMatchObject({ mode: "replace", preamp_db: -2 });
    expect(trackEqSavePending("a")).toBe(true);
    await vi.advanceTimersByTimeAsync(TRACK_EQ_SAVE_DELAY_MS + 1);
    expect(api.putTrackEq).toHaveBeenCalledTimes(1);
    expect(api.putTrackEq).toHaveBeenCalledWith("a", { mode: "replace", bands: [], preamp_db: -2 });
    expect(trackEqFor("a")?.updated_at).toBe("2026-11-30T12:05:00Z");

    // "Use the default for this song" cancels an edit still waiting to be saved.
    editTrackEq("a", { mode: "layer", bands: [], preamp_db: 0 });
    api.removeTrackEq.mockResolvedValue(undefined);
    await removeTrackEq("a");
    await vi.advanceTimersByTimeAsync(TRACK_EQ_SAVE_DELAY_MS + 1);
    expect(api.putTrackEq).toHaveBeenCalledTimes(1);
    expect(trackEqFor("a")).toBeNull();
  });

  it("tells the editor when a save fails and fetches the stored EQ again", async () => {
    api.putTrackEq.mockRejectedValue(new Error("nope"));
    api.lookupTrackEqs.mockResolvedValue({ items: [eq("a", "layer")] });
    const onError = vi.fn();
    editTrackEq("a", { mode: "replace", bands: [], preamp_db: 0 }, onError);
    await vi.advanceTimersByTimeAsync(TRACK_EQ_SAVE_DELAY_MS + 1);
    await settle();
    expect(onError).toHaveBeenCalled();
    expect(trackEqFor("a")?.mode).toBe("layer");
  });
});

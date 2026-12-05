import { beforeEach, describe, expect, it, vi } from "vitest";
import { engineChanges, engineDirty, engineDraftFrom, engineProblems, watchServerSettingsApi, watchServerSettingsKey } from "./server-settings";

const calls: { method: string; path: string; body?: unknown }[] = [];
let stored: Record<string, unknown> = {};
vi.mock("@/lib/api/client", () => ({
  api: {
    get: (path: string) => {
      calls.push({ method: "get", path });
      return Promise.resolve(stored);
    },
    put: (path: string, body: unknown) => {
      calls.push({ method: "put", path, body });
      return Promise.resolve(body);
    },
  },
}));

beforeEach(() => {
  calls.length = 0;
  stored = {};
});

describe("the watch settings group", () => {
  it("reads the group again on every save and merges only the changed keys (PUT replaces the whole group)", async () => {
    stored = { radar_size: 80, usage_days: 30, max_calendar_feeds_per_user: 5 };
    // A copy read earlier is never what's written back: another section saved radar_size since.
    const saved = await watchServerSettingsApi.save({ max_calendar_feeds_per_user: 2 });
    expect(calls).toEqual([
      { method: "get", path: "/settings/watch" },
      { method: "put", path: "/settings/watch", body: { radar_size: 80, usage_days: 30, max_calendar_feeds_per_user: 2 } },
    ]);
    expect(saved).toEqual({ radar_size: 80, usage_days: 30, max_calendar_feeds_per_user: 2 });
    expect(watchServerSettingsKey).toEqual(["settings", "watch"]);
  });
});

describe("the engine's keys", () => {
  const group = {
    batch_detection: false,
    batch_detection_days: 14,
    provider_requests_per_day: { musicbrainz: 1500, listenbrainz: 24 },
    interval_due_hours: 4,
    due_window_days: 3,
    interval_near_hours: 24,
    near_days: 30,
    interval_far_hours: 168,
    active_days: 180,
    interval_inactive_hours: 336,
    jitter_pct: 15,
    backoff_min_minutes: 60,
    backoff_max_hours: 168,
    max_followed_artists_per_user: 500,
    enrollment_confirm_over: 10,
    radar_size: 50,
  };

  it("drafts all fifteen keys, with a row for each provider the server knows", () => {
    const draft = engineDraftFrom(group, ["deezer", "musicbrainz", "Not A Key"]);
    expect(draft.batch_detection).toBe(false);
    expect(draft.numbers.batch_detection_days).toBe(14);
    expect(draft.caps).toEqual({ deezer: "", listenbrainz: "24", musicbrainz: "1500" });
    const changes = engineChanges(draft);
    expect(Object.keys(changes).sort()).toEqual(
      [
        "active_days",
        "backoff_max_hours",
        "backoff_min_minutes",
        "batch_detection",
        "batch_detection_days",
        "due_window_days",
        "enrollment_confirm_over",
        "interval_due_hours",
        "interval_far_hours",
        "interval_inactive_hours",
        "interval_near_hours",
        "jitter_pct",
        "max_followed_artists_per_user",
        "near_days",
        "provider_requests_per_day",
      ].sort(),
    );
    // A provider left empty has no cap of its own: it's not in the map.
    expect(changes.provider_requests_per_day).toEqual({ listenbrainz: 24, musicbrainz: 1500 });
    expect(changes).not.toHaveProperty("radar_size");
  });

  it("falls back to the server's defaults for keys the group doesn't have", () => {
    const draft = engineDraftFrom({});
    expect(draft.batch_detection).toBe(true);
    expect(draft.numbers).toMatchObject({ interval_due_hours: 4, interval_inactive_hours: 336, max_followed_artists_per_user: 500, enrollment_confirm_over: 10 });
    expect(draft.caps).toEqual({});
  });

  it("refuses what the server would: ranges, the intervals' order, back-off and provider caps", () => {
    const ok = engineDraftFrom(group);
    expect(engineProblems(ok)).toEqual({});
    expect(engineProblems({ ...ok, numbers: { ...ok.numbers, jitter_pct: 51 } })).toEqual({ jitter_pct: "A whole number from 0 to 50." });
    expect(engineProblems({ ...ok, numbers: { ...ok.numbers, near_days: Number.NaN } })).toEqual({ near_days: "A whole number from 1 to 365." });
    expect(engineProblems({ ...ok, numbers: { ...ok.numbers, interval_near_hours: 2 } })).toEqual({ interval_near_hours: "Can’t be shorter than the interval around a release date." });
    expect(engineProblems({ ...ok, numbers: { ...ok.numbers, interval_inactive_hours: 100 } })).toEqual({ interval_inactive_hours: "Can’t be shorter than the interval for active artists." });
    expect(engineProblems({ ...ok, numbers: { ...ok.numbers, backoff_min_minutes: 600, backoff_max_hours: 2 } })).toEqual({ backoff_max_hours: "Can’t be shorter than the first wait." });
    expect(engineProblems({ ...ok, caps: { ...ok.caps, musicbrainz: "90000" } })).toEqual({ "caps.musicbrainz": "Empty, or a whole number from 0 to 86400." });
    expect(engineProblems({ ...ok, caps: { ...ok.caps, musicbrainz: "0" } })).toEqual({});
  });

  it("knows when the draft changed", () => {
    const saved = engineDraftFrom(group, ["deezer"]);
    expect(engineDirty(engineDraftFrom(group, ["deezer"]), saved)).toBe(false);
    expect(engineDirty({ ...saved, caps: { ...saved.caps, deezer: "100" } }, saved)).toBe(true);
    expect(engineDirty({ ...saved, batch_detection: true }, saved)).toBe(true);
  });
});

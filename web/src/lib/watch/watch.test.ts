import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ARTIST_WATCH_PARTS, availableArtistParts } from "@/components/watch/artist/artist-watch-panel";
import type { ArtistWatchPart } from "@/components/watch/artist/types";
import { availableReleaseParts, RELEASE_WATCH_PARTS } from "@/components/watch/release/release-watch-panel";
import type { ReleaseWatchPart } from "@/components/watch/release/types";
import { availableSettingsParts, WATCH_SETTINGS_PARTS } from "@/components/watch/settings/settings-page";
import type { WatchSettingsPart } from "@/components/watch/settings/types";
import type { Permission } from "@/lib/api/types";
import { ENTITY_FIELD_TYPES } from "@/lib/flow/editor/fields";
import { notificationTarget } from "@/lib/notifications/notifications";
import { DESTINATION_ROUTES } from "@/lib/workspace/workspace";
import { itemKeyPath, watchKeys, watchPickerApi, watchPickerKeys, watchPreferencesApi, watchQuery } from "./api";
import { activeWatchSection, canUseWatch, WATCH_SECTIONS, type WatchPageKey, visibleWatchSections } from "./nav";
import { staleKeys, watchEventHandler } from "./realtime";
import { GENERATED_PLAYLISTS, LIFECYCLE_LABELS, LIFECYCLES, LIFECYCLES_UPCOMING, NOTIFY_EVENTS, RELEVANCE_FACTORS, TARGET_KIND_LABELS, TARGET_KINDS, WATCH_METRIC_LABELS, WATCH_METRICS, WATCH_REALTIME_EVENTS } from "./types";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const record =
    (method: string) =>
    (path: string, bodyOrOptions?: unknown) => {
      calls.push({ method, path, body: method === "get" || method === "delete" ? undefined : bodyOrOptions });
      return Promise.resolve({});
    };
  return { api: { get: record("get"), post: record("post"), put: record("put"), patch: record("patch"), delete: record("delete") } };
});

beforeEach(() => {
  calls.length = 0;
});

afterEach(() => {
  vi.useRealTimers();
});

const user = (...permissions: Permission[]) => ({ permissions });
const ID = "0193a2b4-0000-7000-8000-000000000001";

describe("watch client", () => {
  it("builds query strings without empty values, repeating array keys", () => {
    expect(watchQuery({ q: "abc", lifecycle: undefined, artist_id: "", cursor: null, limit: 15 })).toBe("?q=abc&limit=15");
    expect(watchQuery({ lifecycle: ["announced", "scheduled"], upcoming: true })).toBe("?lifecycle=announced&lifecycle=scheduled&upcoming=true");
    expect(watchQuery({})).toBe("");
  });

  it("percent-encodes Discovery Inbox keys for paths, keeping the server's escapes intact", () => {
    expect(itemKeyPath(`rg:${ID}`)).toBe(`rg%3A${ID}`);
    // the server escaped "/" as %2F inside the key; the path carries it encoded once more and decodes back to the key
    const key = "ext:feed:https:%2F%2Fexample.org%2Ffeed";
    expect(decodeURIComponent(itemKeyPath(key))).toBe(key);
    expect(itemKeyPath(key)).not.toContain("/");
  });

  it("calls the documented endpoints", async () => {
    await watchPreferencesApi.get();
    await watchPreferencesApi.update({ reminders: false });
    await watchPickerApi.releases("blue");
    await watchPickerApi.release(ID);
    await watchPickerApi.targets();
    expect(calls).toEqual([
      { method: "get", path: "/watch/preferences" },
      { method: "put", path: "/watch/preferences", body: { reminders: false } },
      { method: "get", path: "/watch/releases?q=blue&limit=15" },
      { method: "get", path: `/watch/releases/${ID}` },
      { method: "get", path: "/watch/targets?limit=200" },
    ]);
  });

  it("keeps every query under one root so a reconnect refreshes all of them", () => {
    const keys: (readonly unknown[])[] = [
      watchKeys.preferences,
      watchKeys.overview,
      watchKeys.activity,
      watchKeys.artists,
      watchKeys.releases,
      watchKeys.release(ID),
      watchKeys.targets,
      watchKeys.videos,
      watchKeys.playlists,
      watchKeys.calendar,
      watchKeys.upcoming,
      watchKeys.reminders,
      watchKeys.radar,
      watchKeys.discoveries,
      watchKeys.providers,
      watchKeys.jobs,
      watchPickerKeys.releases("x"),
      watchPickerKeys.release(ID),
      watchPickerKeys.targets,
    ];
    for (const key of keys) expect(key[0]).toBe(watchKeys.all[0]);
    // a release's detail sits under the releases root, so a release change refreshes it with the lists
    expect(watchKeys.release(ID).slice(0, 2)).toEqual([...watchKeys.releases]);
    expect(watchPickerKeys.release(ID)).toEqual(watchKeys.release(ID));
    expect(watchPickerKeys.targets.slice(0, 2)).toEqual([...watchKeys.targets]);
  });
});

describe("watch vocabularies", () => {
  it("labels every lifecycle, target kind and metric", () => {
    for (const l of LIFECYCLES) expect(LIFECYCLE_LABELS[l]).toBeTruthy();
    for (const l of LIFECYCLES_UPCOMING) expect(LIFECYCLES).toContain(l);
    for (const k of TARGET_KINDS) expect(TARGET_KIND_LABELS[k]).toBeTruthy();
    for (const m of WATCH_METRICS) expect(WATCH_METRIC_LABELS[m]).toBeTruthy();
    expect(WATCH_METRICS).toHaveLength(12);
  });

  it("matches the server's preference vocabularies", () => {
    expect(GENERATED_PLAYLISTS).toHaveLength(14);
    expect(RELEVANCE_FACTORS).toHaveLength(12);
    expect(NOTIFY_EVENTS).toHaveLength(12);
    expect(new Set(WATCH_REALTIME_EVENTS).size).toBe(6);
  });
});

describe("watch navigation", () => {
  const all = new Set<WatchPageKey>(WATCH_SECTIONS.map((s) => s.key));

  it("lists the spec's sections once each, under /watch", () => {
    expect(WATCH_SECTIONS).toHaveLength(17);
    expect(new Set(WATCH_SECTIONS.map((s) => s.key)).size).toBe(17);
    expect(new Set(WATCH_SECTIONS.map((s) => s.href)).size).toBe(17);
    for (const s of WATCH_SECTIONS) expect(s.href === "/watch" || s.href.startsWith("/watch/")).toBe(true);
    expect(WATCH_SECTIONS[0].key).toBe("overview");
    expect(WATCH_SECTIONS.at(-1)?.key).toBe("settings");
  });

  it("opens the center with library.stream only", () => {
    expect(canUseWatch(user("library.stream"))).toBe(true);
    expect(canUseWatch(user("library.view", "collections.use"))).toBe(false);
    expect(canUseWatch(null)).toBe(false);
  });

  it("lists only built sections, in order, hiding ones that need another permission", () => {
    const built = new Set<WatchPageKey>(["settings", "releases", "overview", "playlists", "videos"]);
    expect(visibleWatchSections(user("library.stream"), built).map((s) => s.key)).toEqual(["overview", "videos", "settings"]);
    expect(visibleWatchSections(user("library.stream", "collections.use", "imports.create"), built).map((s) => s.key)).toEqual(["overview", "releases", "playlists", "videos", "settings"]);
    expect(visibleWatchSections(user("collections.use"), all)).toEqual([]);
    expect(visibleWatchSections(user("library.stream"), new Set())).toEqual([]);
  });

  it("matches the longest section, and the overview only exactly", () => {
    const sections = visibleWatchSections(user("library.stream", "collections.use", "imports.create"), all);
    expect(activeWatchSection("/watch", sections)).toBe("/watch");
    expect(activeWatchSection("/watch/", sections)).toBe("/watch");
    expect(activeWatchSection(`/watch/releases/${ID}`, sections)).toBe("/watch/releases");
    expect(activeWatchSection("/watch/radar", sections)).toBe("/watch/radar");
    expect(activeWatchSection("/watch/unknown", sections)).toBeNull();
    expect(activeWatchSection("/watch", sections.filter((s) => s.key !== "overview"))).toBeNull();
  });
});

describe("watch live updates", () => {
  it("knows which queries an event makes stale", () => {
    expect(staleKeys({ type: "watch.progress", payload: { job_id: ID, state: "running" } })).toEqual([watchKeys.jobs]);
    expect(staleKeys({ type: "watch.progress", payload: { job_id: ID, state: "completed" } })).toEqual([watchKeys.jobs, watchKeys.overview]);
    const release = staleKeys({ type: "watch.release_changed", payload: { release_group_ids: ["a", 3], count: 1 } });
    expect(release).toContainEqual(watchKeys.calendar);
    expect(release).toContainEqual(watchKeys.release("a"));
    expect(release).toHaveLength(6);
    expect(staleKeys({ type: "watch.discoveries_changed", payload: { count: 2 } })).toEqual([watchKeys.discoveries, watchKeys.overview]);
    expect(staleKeys({ type: "watch.reminder_due", payload: {} })).toEqual([watchKeys.reminders, watchKeys.upcoming]);
    expect(staleKeys({ type: "watch.monitoring_changed", payload: {} })).toContainEqual(watchKeys.artists);
    expect(staleKeys({ type: "watch.radar_updated", payload: {} })).toEqual([watchKeys.radar, watchKeys.playlists]);
    expect(staleKeys({ type: "quality.review_changed", payload: {} })).toEqual([]);
  });

  it("handles every server event type", () => {
    for (const type of WATCH_REALTIME_EVENTS) expect(staleKeys({ type, payload: { state: "completed" } }).length, type).toBeGreaterThan(0);
  });

  it("batches a burst of events into one refresh round", () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    const handler = watchEventHandler(client, 1000);
    for (let i = 0; i < 50; i++) handler.handle({ type: "watch.discoveries_changed", payload: { count: i } });
    handler.handle({ type: "quality.review_changed", payload: {} });
    expect(invalidate).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1000);
    const keys = invalidate.mock.calls.map(([arg]) => JSON.stringify((arg as { queryKey: unknown }).queryKey));
    expect(keys.sort()).toEqual([JSON.stringify(watchKeys.discoveries), JSON.stringify(watchKeys.overview)].sort());
    handler.resync();
    expect(invalidate).toHaveBeenLastCalledWith({ queryKey: watchKeys.all });
    handler.handle({ type: "watch.reminder_due", payload: {} });
    handler.stop();
    vi.advanceTimersByTime(5000);
    expect(invalidate).toHaveBeenCalledTimes(3);
  });
});

describe("composition shells", () => {
  it("compose each area's part in a fixed order", () => {
    expect(WATCH_SETTINGS_PARTS.map((p) => p.heading)).toHaveLength(8);
    expect(ARTIST_WATCH_PARTS.map((p) => p.heading)).toHaveLength(6);
    expect(RELEASE_WATCH_PARTS.map((p) => p.heading)).toHaveLength(4);
    for (const parts of [WATCH_SETTINGS_PARTS, ARTIST_WATCH_PARTS, RELEASE_WATCH_PARTS]) expect(new Set(parts.map((p) => p.heading)).size).toBe(parts.length);
  });

  it("keep only available parts, in order", () => {
    const artist = (heading: string, available: boolean): ArtistWatchPart => ({ heading, available, Component: () => null });
    expect(availableArtistParts([artist("A", true), artist("B", false), artist("C", true)]).map((p) => p.heading)).toEqual(["A", "C"]);
    const release = (heading: string, available: boolean): ReleaseWatchPart => ({ heading, available, Component: () => null });
    expect(availableReleaseParts([release("A", false), release("B", true)]).map((p) => p.heading)).toEqual(["B"]);
  });

  it("show the server section only to people who manage the server", () => {
    const part = (heading: string, serverOnly?: boolean): WatchSettingsPart => ({ heading, available: true, serverOnly, Component: () => null });
    const parts = [part("Mine"), part("Server", true)];
    expect(availableSettingsParts(false, parts).map((p) => p.heading)).toEqual(["Mine"]);
    expect(availableSettingsParts(true, parts).map((p) => p.heading)).toEqual(["Mine", "Server"]);
    expect(WATCH_SETTINGS_PARTS.find((p) => p.heading === "Server")?.serverOnly).toBe(true);
  });
});

describe("watch in shared registries", () => {
  it("opens watch notifications on the release, else the Watch center", () => {
    expect(notificationTarget({ category: "watch", data: { release_group_id: ID } })).toBe(`/watch/releases/${ID}`);
    expect(notificationTarget({ category: "watch", data: { release_group_id: "not-an-id" } })).toBe("/watch");
    expect(notificationTarget({ category: "watch", data: {} })).toBe("/watch");
  });

  it("pins the Watch center and offers Flow's two Watch pickers", () => {
    expect(DESTINATION_ROUTES.watch).toBe("/watch");
    expect(ENTITY_FIELD_TYPES.has("release_group")).toBe(true);
    expect(ENTITY_FIELD_TYPES.has("monitoring_target")).toBe(true);
  });
});

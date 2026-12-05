import { beforeEach, describe, expect, it, vi } from "vitest";
import { watchKeys } from "./api";
import {
  commonActions,
  DEFAULT_RELEVANCE_WEIGHTS,
  discoveryKeys,
  formatReleaseDate,
  GENERATED_GROUPS,
  generatedApi,
  INBOX_KIND_LABELS,
  inboxApi,
  itemHref,
  joinLabels,
  latestSnoozeDay,
  radarApi,
  reasonSummary,
  refreshLabel,
  RELEVANCE_FACTOR_LABELS,
  RELEVANCE_ORDER,
  runInboxAction,
  snoozeUntil,
  sourceLabel,
} from "./discovery";
import { GENERATED_PLAYLISTS, INBOX_KINDS, RELEVANCE_FACTORS, type InboxItem } from "./types";

const get = vi.fn();
const post = vi.fn();
const put = vi.fn();
vi.mock("@/lib/api/client", () => ({ api: { get: (...a: unknown[]) => get(...a), post: (...a: unknown[]) => post(...a), put: (...a: unknown[]) => put(...a), patch: vi.fn(), delete: vi.fn() } }));

const ID = "0193a2b4-0000-7000-8000-000000000001";

function item(over: Partial<InboxItem> = {}): InboxItem {
  return {
    item_key: "rg:1",
    kind: "new_release",
    title: "Dunes",
    subtitle: null,
    source: "changes",
    observed_at: "2026-12-01T10:00:00Z",
    reasons: [],
    actions: ["wishlist", "dismiss", "snooze", "ignore", "done"],
    playable: false,
    release_group_id: null,
    artist_id: null,
    musicbrainz_artist_id: null,
    track_id: null,
    external_recording_id: null,
    music_video_id: null,
    target_id: null,
    collection_id: null,
    missing_recording_id: null,
    change_event_id: null,
    score: null,
    state: null,
    snooze_until: null,
    details: {},
    ...over,
  };
}

beforeEach(() => {
  get.mockResolvedValue({});
  post.mockResolvedValue({ done: ["rg:1"], failed: [] });
  put.mockResolvedValue({});
});

describe("the WD client", () => {
  it("keeps its query keys under the Watch roots, so real-time invalidations reach them", () => {
    expect(discoveryKeys.radar.slice(0, 2)).toEqual(watchKeys.radar);
    expect(discoveryKeys.snapshots.slice(0, 2)).toEqual(watchKeys.radar);
    expect(discoveryKeys.generated.slice(0, 2)).toEqual(watchKeys.playlists);
    expect(discoveryKeys.inbox({ state: "open" }).slice(0, 2)).toEqual(watchKeys.discoveries);
    expect(discoveryKeys.item("rg:1").slice(0, 2)).toEqual(watchKeys.discoveries);
  });

  it("calls the documented routes, percent-encoding item keys", async () => {
    await radarApi.get();
    await radarApi.refresh();
    await radarApi.snapshots();
    await generatedApi.list();
    await generatedApi.set("new_releases", { enabled: false, keep: true });
    await inboxApi.list({ state: "snoozed", kind: ["new_release", "upcoming"], sort: "relevance", artist_id: ID, q: "" });
    await inboxApi.decide("rg:a/b", "snooze", "2026-12-08T08:00:00.000Z");
    await inboxApi.decide("rg:1", "dismiss");
    await inboxApi.approve("missing:1", { mode: "ask" });
    expect(get.mock.calls.map((c) => c[0])).toEqual([
      "/watch/radar",
      "/watch/radar/snapshots",
      "/watch/playlists/generated",
      `/watch/discoveries?state=snoozed&kind=new_release&kind=upcoming&sort=relevance&artist_id=${ID}`,
    ]);
    expect(post.mock.calls).toEqual([
      ["/watch/radar/refresh"],
      ["/watch/discoveries/rg%3Aa%2Fb/snooze", { until: "2026-12-08T08:00:00.000Z" }],
      ["/watch/discoveries/rg%3A1/dismiss", undefined],
      ["/watch/discoveries/missing%3A1/approve", { params: { mode: "ask" } }],
    ]);
    expect(put).toHaveBeenCalledWith("/watch/playlists/generated/new_releases", { enabled: false, keep: true });
  });

  it("runs one action by its own route, or through the bulk route, and reports a bulk failure", async () => {
    await runInboxAction("rg:1", "ignore");
    expect(post).toHaveBeenLastCalledWith("/watch/discoveries/rg%3A1/ignore", undefined);
    await runInboxAction("rg:1", "approve");
    expect(post).toHaveBeenLastCalledWith("/watch/discoveries/rg%3A1/approve", { params: {} });
    await runInboxAction("rg:1", "add_to_playlist", { playlist_id: ID });
    expect(post).toHaveBeenLastCalledWith("/watch/discoveries/actions", { item_keys: ["rg:1"], action: "add_to_playlist", params: { playlist_id: ID } });
    post.mockResolvedValueOnce({ done: [], failed: [{ key: "rg:1", error: "conflict", message: "Your Wishlist is full." }] });
    await expect(runInboxAction("rg:1", "wishlist")).rejects.toThrow("Your Wishlist is full.");
    await expect(runInboxAction("rg:1", "play")).rejects.toThrow(/in the app/);
  });

  it("sends a bulk snooze with its end", async () => {
    await inboxApi.bulk(["rg:1", "rg:2"], "snooze", {}, "2026-12-08T08:00:00.000Z");
    expect(post).toHaveBeenLastCalledWith("/watch/discoveries/actions", { item_keys: ["rg:1", "rg:2"], action: "snooze", params: {}, snooze_until: "2026-12-08T08:00:00.000Z" });
  });
});

describe("labels and vocabularies", () => {
  it("label every inbox kind and relevance factor, and group every generated playlist but the Radar once", () => {
    expect(Object.keys(INBOX_KIND_LABELS).sort()).toEqual([...INBOX_KINDS].sort());
    expect(Object.keys(RELEVANCE_FACTOR_LABELS).sort()).toEqual([...RELEVANCE_FACTORS].sort());
    expect([...RELEVANCE_ORDER].sort()).toEqual([...RELEVANCE_FACTORS].sort());
    expect(Object.keys(DEFAULT_RELEVANCE_WEIGHTS).sort()).toEqual([...RELEVANCE_FACTORS].sort());
    // the rule's weight is the largest by default, like the server's
    expect(DEFAULT_RELEVANCE_WEIGHTS.monitoring_priority).toBe(Math.max(...Object.values(DEFAULT_RELEVANCE_WEIGHTS)));
    const grouped = GENERATED_GROUPS.flatMap((g) => g.keys);
    expect(new Set(grouped).size).toBe(grouped.length);
    expect([...grouped, "release_radar"].sort()).toEqual([...GENERATED_PLAYLISTS].sort());
  });

  it("name the listening factors personalization turns off", () => {
    const listening = RELEVANCE_ORDER.filter((f) => RELEVANCE_FACTOR_LABELS[f].listening);
    expect(listening.sort()).toEqual(["artist_affinity", "favourites", "genres", "listening_frequency", "version_preferences"]);
  });

  it("read sources, lists and dates as people do", () => {
    expect(sourceLabel("videos")).toBe("music videos");
    expect(sourceLabel("new_thing")).toBe("new thing");
    expect(joinLabels([])).toBe("");
    expect(joinLabels(["a"])).toBe("a");
    expect(joinLabels(["a", "b", "c"])).toBe("a, b and c");
    expect(formatReleaseDate("2026-12-03")).toBe("3 December 2026");
    expect(formatReleaseDate("2026-05")).toBe("May 2026");
    expect(formatReleaseDate("2026")).toBe("2026");
    expect(formatReleaseDate(null)).toBeNull();
    expect(refreshLabel(null)).toBe("When the library changes");
    expect(refreshLabel(24)).toBe("Every day");
    expect(refreshLabel(168)).toBe("Every 7 days");
    expect(refreshLabel(6)).toBe("Every 6 hours");
    expect(reasonSummary([{ code: "follows_artist", text: "You follow A." }, { code: "recent", text: "New this week." }])).toBe("You follow A. New this week.");
    expect(reasonSummary([])).toBeNull();
  });
});

describe("snoozing", () => {
  const now = new Date(2026, 11, 5, 15, 30);

  it("ends tomorrow at 8:00, in a week, in a month or on a chosen future day", () => {
    expect(new Date(snoozeUntil("tomorrow", now)!).getTime()).toBe(new Date(2026, 11, 6, 8, 0).getTime());
    expect(new Date(snoozeUntil("next_week", now)!).getTime()).toBe(new Date(2026, 11, 12, 15, 30).getTime());
    expect(new Date(snoozeUntil("next_month", now)!).getTime()).toBe(new Date(2027, 0, 5, 15, 30).getTime());
    expect(new Date(snoozeUntil("custom", now, "2027-02-01")!).getTime()).toBe(new Date(2027, 1, 1, 8, 0).getTime());
    expect(snoozeUntil("custom", now, "")).toBeNull();
    expect(snoozeUntil("custom", now, "2026-12-01")).toBeNull();
    expect(latestSnoozeDay(now)).toBe("2027-12-04");
  });
});

describe("items", () => {
  it("offer in bulk only what every selected item offers (never in-app actions, never a choice per item)", () => {
    expect(commonActions([])).toEqual([]);
    const a = item({ actions: ["play", "wishlist", "add_to_playlist", "dismiss", "snooze"] });
    const b = item({ actions: ["approve", "wishlist", "add_to_playlist", "dismiss"] });
    expect(commonActions([a, b])).toEqual(["wishlist", "dismiss"]);
    expect(commonActions([a])).toEqual(["wishlist", "dismiss", "snooze"]);
  });

  it("lead to an in-app link, the release, the collection, the videos, the watched playlist or the artist", () => {
    expect(itemHref(item({ release_group_id: ID }))).toBe(`/watch/releases/${ID}`);
    expect(itemHref(item({ details: { link: "/collections/missing?focus=1" } }))).toBe("/collections/missing?focus=1");
    // a review item of a known release still leads to Collections' review, where it can be decided
    expect(itemHref(item({ release_group_id: ID, details: { link: "/collections/missing?focus=1" } }))).toBe("/collections/missing?focus=1");
    expect(itemHref(item({ details: { subscription_id: ID } }))).toBe(`/subscriptions/${ID}`);
    expect(itemHref(item({ details: { subscription_id: "../admin" } }))).toBeNull();
    expect(itemHref(item({ details: { link: "//evil.example" } }))).toBeNull();
    expect(itemHref(item({ details: { link: "https://evil.example" } }))).toBeNull();
    expect(itemHref(item({ collection_id: ID }))).toBe(`/collections/${ID}`);
    expect(itemHref(item({ music_video_id: ID }))).toBe("/watch/videos");
    expect(itemHref(item({ artist_id: ID }))).toBe(`/artists/${ID}`);
    expect(itemHref(item())).toBeNull();
  });
});

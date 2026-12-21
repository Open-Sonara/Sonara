import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { explorerItem, R_IDS } from "@/components/vault/recovery/restore-fixtures";
import {
  browsable,
  explorerApi,
  explorerKeys,
  isoToLocal,
  itemDetails,
  kindVisible,
  localToIso,
  notRestorableReason,
  offsetText,
  restoreBlock,
  restoreType,
  type RestoreViewer,
} from "./explorer";
import { vaultKeys } from "./realtime";

const me = R_IDS.me;
const user: RestoreViewer = { id: me, restore: false, manage: false };
const restorer: RestoreViewer = { id: me, restore: true, manage: false };
const manager: RestoreViewer = { id: "someone", restore: true, manage: true };

describe("explorer client", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ state: "ready", items: [], next_cursor: null }), { status: 200, headers: { "Content-Type": "application/json" } })));
  });
  afterEach(() => vi.unstubAllGlobals());

  const url = (n = 0) => new URL(String(vi.mocked(fetch).mock.calls[n]?.[0]), "http://x");

  it("asks for a point's contents with only the filters given", async () => {
    await explorerApi.contents(R_IDS.point, { kind: "tracks", q: "  blue ", include_deleted: true }, "c1");
    const u = url();
    expect(u.pathname).toBe(`/api/v1/vault/recovery-points/${R_IDS.point}/contents`);
    expect(u.searchParams.get("kind")).toBe("tracks");
    expect(u.searchParams.get("q")).toBe("blue");
    // the server's default includes deleted ones: only `false` is sent
    expect(u.searchParams.has("include_deleted")).toBe(false);
    expect(u.searchParams.get("cursor")).toBe("c1");
    await explorerApi.contents(R_IDS.point, { kind: "tracks", include_deleted: false });
    expect(url(1).searchParams.get("include_deleted")).toBe("false");
  });

  it("reads sections, one entity, comparisons and changes between dates", async () => {
    await explorerApi.section(R_IDS.point, "deleted");
    expect(url(0).searchParams.get("section")).toBe("deleted");
    await explorerApi.entity(R_IDS.point, "playlists", R_IDS.playlist);
    expect(url(1).pathname).toBe(`/api/v1/vault/recovery-points/${R_IDS.point}/contents/playlists/${R_IDS.playlist}`);
    await explorerApi.compare(R_IDS.point, R_IDS.point2, null, "added");
    const body = JSON.parse(String((vi.mocked(fetch).mock.calls[2]?.[1] as RequestInit).body));
    // kind and change go together: a change without a kind is left out
    expect(body).toEqual({ from_point_id: R_IDS.point, to_point_id: R_IDS.point2, limit: 50 });
    await explorerApi.changes("2026-12-01T00:00:00.000Z", "2026-12-02T00:00:00.000Z", "tracks", "removed");
    const changes = url(3);
    expect(changes.pathname).toBe("/api/v1/vault/changes");
    expect(changes.searchParams.get("from")).toBe("2026-12-01T00:00:00.000Z");
    expect(changes.searchParams.get("kind")).toBe("tracks");
    expect(changes.searchParams.get("change")).toBe("removed");
  });

  it("keeps a point's queries under its realtime key", () => {
    expect(explorerKeys.contents(R_IDS.point, {}).slice(0, 3)).toEqual([...vaultKeys.point(R_IDS.point)]);
    expect(explorerKeys.entity(R_IDS.point, "tracks", "x").slice(0, 3)).toEqual([...vaultKeys.point(R_IDS.point)]);
    expect(explorerKeys.compare(R_IDS.point, R_IDS.point2, null, null).slice(0, 3)).toEqual([...vaultKeys.point(R_IDS.point)]);
    expect(explorerKeys.pointList.slice(0, 2)).toEqual([...vaultKeys.points]);
  });
});

describe("explorer logic", () => {
  it("shows accounts and settings to managers, profiles and files to restorers", () => {
    expect(kindVisible("tracks", { restore: false, manage: false })).toBe(true);
    expect(kindVisible("profiles", { restore: false, manage: false })).toBe(false);
    expect(kindVisible("media", { restore: true, manage: false })).toBe(true);
    expect(kindVisible("users", { restore: true, manage: false })).toBe(false);
    expect(kindVisible("settings", { restore: false, manage: true })).toBe(true);
  });

  it("maps Explorer kinds to restore types, and says why artists and accounts aren't", () => {
    expect(restoreType({ kind: "tracks" })).toBe("recording");
    expect(restoreType({ kind: "folders" })).toBe("playlist_folder");
    expect(restoreType({ kind: "blends", type: "duo" })).toBe("blend");
    expect(restoreType({ kind: "dashboards" })).toBe("insights_dashboard");
    expect(restoreType({ kind: "reports", type: "personal" })).toBe("insights_report");
    expect(restoreType({ kind: "visualizer_presets", type: "particles" })).toBe("visualizer_preset");
    expect(restoreType({ kind: "visualizer_collections" })).toBe("visualizer_collection");
    expect(restoreType({ kind: "profiles", type: "quality_profile" })).toBe("quality_profile");
    expect(restoreType({ kind: "profiles", type: "monitoring_profile" })).toBeNull();
    expect(restoreType({ kind: "media", type: "audio" })).toBe("audio_file");
    expect(restoreType({ kind: "media", type: "artwork" })).toBeNull();
    expect(restoreType({ kind: "artists" })).toBeNull();
    expect(notRestorableReason({ kind: "artists" })).toMatch(/albums and recordings/);
    expect(notRestorableReason({ kind: "users" })).toMatch(/whole server/);
  });

  it("follows the server's rules on who may restore what", () => {
    const track = explorerItem();
    expect(restoreBlock(track, user)).toMatch(/vault\.restore/);
    expect(restoreBlock(track, restorer)).toBeNull();
    const mine = explorerItem({ kind: "playlists", owner_id: me, name: "Mine" });
    const theirs = explorerItem({ kind: "playlists", owner_id: "other", name: "Theirs" });
    expect(restoreBlock(mine, user)).toBeNull();
    expect(restoreBlock(theirs, restorer)).toMatch(/owner or a Vault manager/);
    expect(restoreBlock(theirs, manager)).toBeNull();
    const blend = explorerItem({ kind: "blends", owner_id: "other", name: "Road trip", type: "duo" });
    expect(kindVisible("blends", { restore: false, manage: false })).toBe(true);
    expect(restoreBlock(blend, restorer)).toMatch(/owner or a Vault manager/);
    expect(restoreBlock({ ...blend, owner_id: me }, user)).toBeNull();
    expect(itemDetails({ ...blend, artists: undefined, album: undefined, duration_ms: undefined, year: undefined })).toBe("Duo");
    // a library-wide collection belongs to no one
    expect(restoreBlock(explorerItem({ kind: "collections", owner_id: null }), user)).toMatch(/whole library/);
    expect(restoreBlock(explorerItem({ kind: "settings", id: "playback", owner_id: null }), restorer)).toMatch(/Vault managers/);
    expect(restoreBlock(explorerItem({ kind: "artists" }), manager)).toMatch(/albums and recordings/);
  });

  it("describes items, offsets and points", () => {
    expect(itemDetails(explorerItem({ year: 1969, explicit: true }))).toBe("Joni Mitchell · Clouds · 1969 · Explicit");
    expect(itemDetails(explorerItem({ kind: "playlists", artists: undefined, album: undefined, duration_ms: undefined, entry_count: 1, type: "smart" }))).toBe("1 track · Smart playlist");
    expect(itemDetails(explorerItem({ artists: [{ name: "A" }, { name: "B" }], album: { title: "T" } }))).toBe("A, B · T");
    expect(offsetText(20)).toBe("less than a minute");
    expect(offsetText(3 * 3600)).toBe("3 hours");
    expect(offsetText(3 * 86_400)).toBe("3 days");
    expect(browsable({ status: "partial" })).toBe(true);
    expect(browsable({ status: "creating" })).toBe(false);
  });

  it("turns datetime-local values into ISO times and back", () => {
    expect(localToIso("")).toBeNull();
    expect(localToIso("not a date")).toBeNull();
    const iso = localToIso("2026-12-01T10:30");
    expect(iso).not.toBeNull();
    expect(isoToLocal(iso ?? "")).toBe("2026-12-01T10:30");
  });
});

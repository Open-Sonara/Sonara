import { describe, expect, it } from "vitest";
import type { LibraryEntry } from "@/lib/api/types";
import {
  applyMove,
  buildTree,
  contextKey,
  canNest,
  DEFAULT_LAYOUT,
  destinationRoute,
  dropMove,
  entryDetails,
  entryHref,
  entrySubtitle,
  lengthLabel,
  pinMove,
  filterDownloads,
  folderChoices,
  mergeLayout,
  mobileTabs,
  modeForWidth,
  moveTarget,
  moveToFolder,
  routableDestinations,
  visibleRows,
} from "./workspace";

const e = (key: string, over: Partial<LibraryEntry> = {}): LibraryEntry => ({
  key,
  kind: key.split(":")[0] === "folder" ? "folder" : "playlist",
  id: key.split(":")[1] ?? null,
  title: key,
  subtitle: null,
  description: null,
  artwork_url: null,
  cover_urls: [],
  folder_id: null,
  position: null,
  pinned: false,
  creator: null,
  is_owner: true,
  track_count: null,
  duration_ms: null,
  added_at: null,
  last_played_at: null,
  play_count: 0,
  hidden: false,
  actions: [],
  destination: null,
  ...over,
});

const items = [
  e("liked", { kind: "liked", pinned: true }),
  e("playlist:a"),
  e("folder:f"),
  e("playlist:b", { folder_id: "f" }),
  e("folder:g", { folder_id: "f" }),
  e("playlist:c", { folder_id: "g" }),
  e("playlist:d"),
  e("playlist:orphan", { folder_id: "missing" }),
];

describe("the library tree", () => {
  it("builds folders from folder_id, keeping order and depth", () => {
    const tree = buildTree(items);
    expect(tree.map((n) => n.entry.key)).toEqual(["liked", "playlist:a", "folder:f", "playlist:d", "playlist:orphan"]);
    const f = tree[2];
    expect(f.children.map((n) => n.entry.key)).toEqual(["playlist:b", "folder:g"]);
    expect(f.children[1].children[0]).toMatchObject({ depth: 2, entry: { key: "playlist:c" } });
  });

  it("shows folder contents only when expanded", () => {
    const tree = buildTree(items);
    expect(visibleRows(tree, new Set()).map((n) => n.entry.key)).toEqual(["liked", "playlist:a", "folder:f", "playlist:d", "playlist:orphan"]);
    expect(visibleRows(tree, new Set(["f"])).map((n) => n.entry.key)).toEqual(["liked", "playlist:a", "folder:f", "playlist:b", "folder:g", "playlist:d", "playlist:orphan"]);
  });
});

describe("moving", () => {
  it("moves up before the previous sibling and down after the next", () => {
    expect(moveTarget(items, "playlist:d", -1)).toEqual({ key: "playlist:d", before: "folder:f" });
    expect(moveTarget(items, "playlist:a", 1)).toEqual({ key: "playlist:a", after: "folder:f" });
    expect(moveTarget(items, "playlist:b", 1)).toEqual({ key: "playlist:b", after: "folder:g" });
    expect(moveTarget(items, "playlist:b", -1)).toBeNull();
    expect(moveTarget(items, "liked", -1)).toBeNull();
  });

  it("keeps pinned entries among the pins", () => {
    const pinned = [e("playlist:x", { pinned: true }), e("playlist:y", { pinned: true }), e("playlist:z")];
    expect(moveTarget(pinned, "playlist:y", -1)).toEqual({ key: "playlist:y", before: "playlist:x" });
    expect(moveTarget(pinned, "playlist:y", 1)).toBeNull();
  });

  it("offers only own folders that aren't the entry or inside it", () => {
    expect(folderChoices(items, "playlist:a").map((x) => x.key)).toEqual(["folder:f", "folder:g"]);
    expect(folderChoices(items, "folder:f").map((x) => x.key)).toEqual([]);
    expect(moveToFolder("playlist:a", null)).toEqual({ key: "playlist:a", folder_id: null });
  });

  it("filters downloads by what this device has", () => {
    expect(filterDownloads(items, new Set(["liked", "playlist:c"])).map((x) => x.key)).toEqual(["liked", "playlist:c"]);
  });
});

describe("drag and drop", () => {
  const album = e("album:x", { kind: "album", is_owner: false });
  const shared = e("playlist:s", { is_owner: false });
  it("reorders every entry, but only your playlists and folders go into folders", () => {
    expect(canNest(e("playlist:a"))).toBe(true);
    expect(canNest(album)).toBe(false);
    expect(canNest(shared)).toBe(false);
    // Phase 42: everyone in a Blend files it in folders of their own
    const blend = e("blend:b", { kind: "blend", is_owner: false, subtitle: "Blend · 2 participants" });
    expect(canNest(blend)).toBe(true);
    expect(dropMove(blend, e("folder:f"), "inside")).toEqual({ key: "blend:b", folder_id: "f" });
    expect(entryHref(blend)).toBe("/blends/b");
    expect(entrySubtitle(blend)).toBe("Blend · 2 participants");
    expect(destinationRoute("blends")).toBe("/blends");
    expect(dropMove(album, e("playlist:a"), "before")).toEqual({ key: "album:x", before: "playlist:a" });
    expect(dropMove(shared, e("playlist:d"), "after")).toEqual({ key: "playlist:s", after: "playlist:d" });
    expect(dropMove(album, e("folder:f"), "inside")).toBeNull();
    expect(dropMove(album, e("playlist:b", { folder_id: "f" }), "before")).toBeNull();
    expect(dropMove(e("playlist:a"), e("folder:f"), "inside")).toEqual({ key: "playlist:a", folder_id: "f" });
    expect(dropMove(e("playlist:a"), e("playlist:b", { folder_id: "f" }), "after")).toEqual({ key: "playlist:a", after: "playlist:b", folder_id: "f" });
    expect(dropMove(e("playlist:b", { folder_id: "f" }), e("playlist:a"), "before")).toEqual({ key: "playlist:b", before: "playlist:a", folder_id: null });
    expect(dropMove(e("playlist:a"), e("playlist:a"), "before")).toBeNull();
    expect(dropMove(e("playlist:b", { folder_id: "f" }), e("folder:f"), "inside")).toBeNull(); // already there
  });
  it("pins by dropping among the pins and unpins by dropping out of them", () => {
    const liked = e("liked", { kind: "liked", pinned: true });
    expect(dropMove(album, liked, "before")).toEqual({ key: "album:x", pinned: true, before: "liked" });
    expect(dropMove(e("playlist:p", { pinned: true }), liked, "after")).toEqual({ key: "playlist:p", after: "liked" });
    expect(dropMove(liked, e("playlist:a"), "after")).toEqual({ key: "liked", after: "playlist:a", pinned: false });
    expect(pinMove(album, items)).toEqual({ key: "album:x", pinned: true, before: "liked" });
    expect(pinMove(album, [])).toEqual({ key: "album:x", pinned: true });
    expect(pinMove(liked, items)).toBeNull();
  });
});

describe("what's playing", () => {
  it("names the entry a playback context came from", () => {
    expect(contextKey({ type: "playlist", id: "p1" })).toBe("playlist:p1");
    expect(contextKey({ type: "blend", id: "b1" })).toBe("blend:b1");
    expect(contextKey({ type: "album", id: "a1" })).toBe("album:a1");
    expect(contextKey({ type: "liked", id: null })).toBe("liked");
    expect(contextKey({ type: "search", id: null })).toBeNull();
    expect(contextKey({ type: "playlist", id: null })).toBeNull();
    expect(contextKey(null)).toBeNull();
  });
});

describe("showing a move at once", () => {
  const keys = (list: LibraryEntry[]) => list.map((x) => x.key);
  it("places the entry next to its reference, into a folder or the pins, and leaves unknown moves alone", () => {
    expect(keys(applyMove(items, { key: "playlist:d", before: "playlist:a" })).slice(0, 3)).toEqual(["liked", "playlist:d", "playlist:a"]);
    expect(keys(applyMove(items, { key: "playlist:a", after: "playlist:d" })).slice(-2)).toEqual(["playlist:a", "playlist:orphan"]);
    const inside = applyMove(items, { key: "playlist:a", folder_id: "f" });
    expect(inside.at(-1)).toMatchObject({ key: "playlist:a", folder_id: "f" });
    // The tree shows it last in the folder.
    expect(buildTree(inside).find((n) => n.entry.key === "folder:f")!.children.map((n) => n.entry.key)).toEqual(["playlist:b", "folder:g", "playlist:a"]);
    expect(applyMove(items, { key: "playlist:d", pinned: true })[1]).toMatchObject({ key: "playlist:d", pinned: true });
    expect(applyMove(items, { key: "liked", pinned: false, after: "playlist:d" }).find((x) => x.key === "liked")).toMatchObject({ pinned: false });
    expect(applyMove(items, { key: "playlist:a", before: "nope" })).toBe(items);
    expect(applyMove(items, { key: "nope", before: "playlist:a" })).toBe(items);
  });
});

describe("entry details", () => {
  it("shows an album's year, tracks and length, and never says the kind twice", () => {
    const album = e("album:x", { kind: "album", year: 2019, track_count: 12, duration_ms: 2_880_000, last_played_at: "2026-01-02T10:00:00Z", subtitle: "Album · Band" });
    expect(entryDetails(album, () => "Jan 2")).toEqual(["2019", "12 tracks", "48 min", "played Jan 2"]);
    expect(entryDetails(e("playlist:a", { track_count: 1, duration_ms: 4_500_000, description: "Mix" }))).toEqual(["1 track", "1 h 15 min", "Mix"]);
    expect(entryDetails(e("artist:y", { kind: "artist" }))).toEqual([]);
    expect(lengthLabel(30_000)).toBe("30 s");
    expect(entrySubtitle(album)).toBe("Album · Band");
    expect(entrySubtitle({ kind: "artist", subtitle: "Artist · Following", creator: "Y" })).toBe("Artist · Following");
    expect(entrySubtitle({ kind: "artist", subtitle: "Artist", creator: "Y" })).toBe("Artist");
    expect(entrySubtitle({ kind: "page", subtitle: "Management", creator: null })).toBe("Shortcut · Management");
    expect(entrySubtitle({ kind: "folder", subtitle: null, creator: null })).toBe("Folder");
  });
});

describe("destinations", () => {
  it("maps known ids to routes and drops the rest", () => {
    expect(destinationRoute("history")).toBe("/recent");
    expect(destinationRoute("admin-backups")).toBe("/vault");
    expect(destinationRoute("vault")).toBe("/vault");
    expect(destinationRoute("time-machine")).toBe("/time-machine");
    expect(destinationRoute("visualizer")).toBe("/visualizer");
    expect(destinationRoute("versions")).toBe("/versions");
    expect(destinationRoute("version-review")).toBe("/library/version-review");
    expect(destinationRoute("tracks")).toBe("/library?tab=tracks");
    expect(destinationRoute("module:x")).toBeNull();
    const d = (id: string, group: string) => ({ id, key: `page:${id}`, title: id, group, description: "", added: false });
    expect(routableDestinations([d("imports", "management"), d("brand-new", "management"), d("rewind", "library")], "management").map((x) => x.href)).toEqual(["/imports"]);
    expect(entryHref({ kind: "page", id: null, destination: d("duplicates", "management") })).toBe("/library/duplicates");
    expect(entryHref({ kind: "liked", id: null, destination: null })).toBe("/liked");
    expect(entryHref({ kind: "album", id: "1", destination: null })).toBe("/albums/1");
    expect(entryHref({ kind: "module", id: null, destination: null, key: "module:community.example.scanner:scanner" })).toBe("/modules/community.example.scanner/scanner");
    expect(destinationRoute("admin-modules")).toBe("/settings/modules");
    expect(destinationRoute("compilations")).toBe("/compilations");
    expect(entryHref({ kind: "wishlist", id: null, destination: null, key: "wishlist" })).toBe("/wishlist");
    expect(destinationRoute("settings-event-webhooks")).toBe("/settings/developer#event-webhooks");
    const preset = { kind: "visualizer", id: null, destination: null };
    expect(entryHref({ ...preset, key: "visualizer:builtin:aurora" })).toBe("/visualizer?preset=builtin%3Aaurora");
    expect(entryHref({ ...preset, key: "visualizer:something" })).toBeNull();
    expect(entryHref(preset)).toBeNull();
  });
});

describe("layouts", () => {
  it("merges partial changes and clamps widths", () => {
    const next = mergeLayout(DEFAULT_LAYOUT, { left: { width: 2000 }, right: { open: true } });
    expect(next.left).toEqual({ ...DEFAULT_LAYOUT.left, width: 720 });
    expect(next.right.open).toBe(true);
    expect(next.right.width).toBe(340);
    expect(mergeLayout(DEFAULT_LAYOUT, { left: { width: 10 } }).left.width).toBe(72);
    expect(mergeLayout(DEFAULT_LAYOUT, { density: "compact" }).density).toBe("compact");
  });

  it("picks a mode from a dragged width", () => {
    expect([100, 200, 300, 500].map(modeForWidth)).toEqual(["collapsed", "compact", "standard", "expanded"]);
  });

  it("keeps 2–5 known mobile tabs", () => {
    expect(mobileTabs(undefined)).toEqual(["home", "search", "discover", "library"]);
    expect(mobileTabs(["home", "bogus"])).toEqual(["home", "search", "discover", "library"]);
    expect(mobileTabs(["home", "library", "rewind", "history", "management", "search"])).toEqual(["home", "library", "rewind", "history", "management"]);
  });
});

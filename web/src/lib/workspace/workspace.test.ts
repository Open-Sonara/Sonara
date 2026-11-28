import { describe, expect, it } from "vitest";
import type { LibraryEntry } from "@/lib/api/types";
import {
  buildTree,
  DEFAULT_LAYOUT,
  destinationRoute,
  entryHref,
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

describe("destinations", () => {
  it("maps known ids to routes and drops the rest", () => {
    expect(destinationRoute("history")).toBe("/recent");
    expect(destinationRoute("admin-backups")).toBe("/settings/backups");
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

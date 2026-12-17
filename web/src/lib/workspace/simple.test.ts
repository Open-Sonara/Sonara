import { describe, expect, it } from "vitest";
import type { LibraryEntry, Permission, WorkspaceLayout } from "@/lib/api/types";
import { activeNavKey, nextFocusIndex, simpleNavItems, simplePlaylists } from "./simple";
import { DEFAULT_LAYOUT, mergeLayout, SIDEBAR_STYLES, sidebarStyle } from "./workspace";

const entry = (key: string, kind: string, title: string, over: Partial<LibraryEntry> = {}): LibraryEntry => ({
  key,
  kind,
  id: key.split(":")[1] ?? null,
  title,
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

const user = (...permissions: Permission[]) => ({ permissions });

describe("sidebar style", () => {
  it("is the Your Library sidebar unless a layout asks for the simple one", () => {
    expect(sidebarStyle(DEFAULT_LAYOUT)).toBe("library");
    expect(sidebarStyle({ left: { ...DEFAULT_LAYOUT.left, style: "simple" } })).toBe("simple");
    // Layouts saved before Phase 24 have no style.
    expect(sidebarStyle({ left: { mode: "standard", view: "list", width: 300 } } as unknown as WorkspaceLayout)).toBe("library");
    expect(sidebarStyle(null)).toBe("library");
    expect(SIDEBAR_STYLES.map((s) => s.value)).toEqual(["library", "simple"]);
  });

  it("switches with a partial layout change and keeps the rest", () => {
    const simple = mergeLayout(DEFAULT_LAYOUT, { left: { style: "simple" } });
    expect(simple.left).toEqual({ ...DEFAULT_LAYOUT.left, style: "simple" });
    expect(simple.right).toEqual(DEFAULT_LAYOUT.right);
    expect(sidebarStyle(mergeLayout(simple, { left: { style: "library" } }))).toBe("library");
    expect(sidebarStyle(mergeLayout(simple, { left: { width: 260 } }))).toBe("simple");
  });
});

describe("the simple sidebar's main pages", () => {
  it("lists Home, Search, Discover, Library, Genres & moods and Imports in order, with their routes", () => {
    expect(simpleNavItems(user("library.view", "imports.create")).map((i) => [i.label, i.href])).toEqual([
      ["Home", "/"],
      ["Search", "/search"],
      ["Discover", "/discover"],
      ["Library", "/library"],
      ["Genres & moods", "/genres"],
      ["Imports", "/imports"],
    ]);
  });

  it("leaves out what the person may not use", () => {
    expect(simpleNavItems(user("library.view")).map((i) => i.key)).toEqual(["home", "search", "discover", "library", "genres"]);
    expect(simpleNavItems(null).some((i) => i.key === "imports")).toBe(false);
  });

  it("highlights exactly one page, the most specific match", () => {
    const items = simpleNavItems(user("imports.create"));
    expect(activeNavKey(items, "/")).toBe("home");
    expect(activeNavKey(items, "/search")).toBe("search");
    expect(activeNavKey(items, "/genres/123")).toBe("genres");
    expect(activeNavKey(items, "/library/recognition")).toBe("library");
    expect(activeNavKey(items, "/imports/abc")).toBe("imports");
    expect(activeNavKey(items, "/playlists/1")).toBeNull();
    expect(activeNavKey(items, "/searching")).toBeNull();
  });
});

describe("the simple sidebar's playlists", () => {
  it("puts Liked Songs first, then playlists by name, without folders or hidden entries", () => {
    const items = [
      entry("folder:f1", "folder", "Road trips"),
      entry("playlist:b", "playlist", "zebra"),
      entry("liked", "liked", "Liked Songs"),
      entry("playlist:a", "playlist", "Alpha", { folder_id: "f1" }),
      entry("smart_playlist:s", "smart_playlist", "Mix 10"),
      entry("smart_playlist:t", "smart_playlist", "Mix 9"),
      entry("playlist:shared", "playlist", "beach", { is_owner: false }),
      entry("playlist:hidden", "playlist", "Gone", { hidden: true }),
      entry("album:1", "album", "An album"),
    ];
    expect(simplePlaylists(items).map((e) => e.title)).toEqual(["Liked Songs", "Alpha", "beach", "Mix 9", "Mix 10", "zebra"]);
  });

  it("lists each playlist once, and copes with an empty library", () => {
    expect(simplePlaylists([entry("playlist:a", "playlist", "A"), entry("playlist:a", "playlist", "A")])).toHaveLength(1);
    expect(simplePlaylists([])).toEqual([]);
    expect(simplePlaylists([entry("playlist:z", "playlist", "Z"), entry("blend:b", "blend", "Road trip")]).map((e) => e.key)).toEqual(["blend:b", "playlist:z"]); // Phase 42
  });
});

describe("keyboard movement between the sidebar's links", () => {
  it("moves with the arrow keys, Home and End, and stops at the ends", () => {
    expect(nextFocusIndex("ArrowDown", 0, 5)).toBe(1);
    expect(nextFocusIndex("ArrowDown", 4, 5)).toBe(4);
    expect(nextFocusIndex("ArrowUp", 0, 5)).toBe(0);
    expect(nextFocusIndex("ArrowUp", 3, 5)).toBe(2);
    expect(nextFocusIndex("Home", 3, 5)).toBe(0);
    expect(nextFocusIndex("End", 1, 5)).toBe(4);
    expect(nextFocusIndex("ArrowDown", -1, 5)).toBe(0);
    expect(nextFocusIndex("Enter", 1, 5)).toBeNull();
    expect(nextFocusIndex("ArrowDown", 0, 0)).toBeNull();
  });
});

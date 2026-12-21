import type { Destination, LibraryEntry, LibraryFilter, LibraryMove, LibrarySort, WorkspaceLayout } from "@/lib/api/types";
import { moduleKeyHref } from "@/lib/modules/modules";
import { presetHref, readPresetRef } from "@/lib/viz-app/nav";

// --- the library tree ---------------------------------------------------------------------------------------------

export interface TreeNode {
  entry: LibraryEntry;
  depth: number;
  children: TreeNode[];
}

/** Builds the folder tree from the flat list (entries in folders carry `folder_id`); order is kept. */
export function buildTree(items: LibraryEntry[]): TreeNode[] {
  const folders = new Map<string, TreeNode>();
  for (const e of items) if (e.kind === "folder" && e.id) folders.set(e.id, { entry: e, depth: 0, children: [] });
  const roots: TreeNode[] = [];
  for (const e of items) {
    const node = e.kind === "folder" && e.id ? folders.get(e.id)! : { entry: e, depth: 0, children: [] };
    const parent = e.folder_id ? folders.get(e.folder_id) : undefined;
    // A parent that isn't in the list (filtered out, or a cycle) puts the entry at the top level.
    if (parent && parent !== node && !contains(node, parent)) parent.children.push(node);
    else roots.push(node);
  }
  const setDepth = (nodes: TreeNode[], depth: number) => nodes.forEach((n) => ((n.depth = depth), setDepth(n.children, depth + 1)));
  setDepth(roots, 0);
  return roots;
}

function contains(node: TreeNode, target: TreeNode): boolean {
  return node.children.some((c) => c === target || contains(c, target));
}

/** The rows to show: folders open only when expanded. */
/** What the library panel's `expanded_folders` stores for a folder: its id (a UUID), not the entry key. */
export function folderPanelId(e: Pick<LibraryEntry, "id" | "key">): string {
  return e.id ?? e.key.replace(/^folder:/, "");
}

/** Rows to draw: folder contents only when the folder's id is in `expanded`. */
export function visibleRows(tree: TreeNode[], expanded: Set<string>): TreeNode[] {
  const out: TreeNode[] = [];
  const walk = (nodes: TreeNode[]) => {
    for (const n of nodes) {
      out.push(n);
      if (n.entry.kind === "folder" && expanded.has(folderPanelId(n.entry))) walk(n.children);
    }
  };
  walk(tree);
  return out;
}

/** The siblings of an entry (same parent, same pinned group), in order. */
export function siblingsOf(items: LibraryEntry[], key: string): LibraryEntry[] {
  const entry = items.find((e) => e.key === key);
  if (!entry) return [];
  return items.filter((e) => e.pinned === entry.pinned && (entry.pinned || (e.folder_id ?? null) === (entry.folder_id ?? null)));
}

/** The move for "Move up" / "Move down": before the previous sibling or after the next one; null at an edge. */
export function moveTarget(items: LibraryEntry[], key: string, direction: -1 | 1): { key: string; before?: string; after?: string } | null {
  const siblings = siblingsOf(items, key);
  const index = siblings.findIndex((e) => e.key === key);
  const neighbour = siblings[index + direction];
  if (index < 0 || !neighbour) return null;
  return direction === -1 ? { key, before: neighbour.key } : { key, after: neighbour.key };
}

/** The move for "Move to folder…": into a folder (or the top level with null), at the end. */
export function moveToFolder(key: string, folderId: string | null): { key: string; folder_id: string | null } {
  return { key, folder_id: folderId };
}

/** Folders an entry may move into: not itself, not inside itself. */
export function folderChoices(items: LibraryEntry[], key: string): LibraryEntry[] {
  const entry = items.find((e) => e.key === key);
  const descendants = new Set<string>();
  if (entry?.kind === "folder" && entry.id) {
    const stack = [entry.id];
    while (stack.length) {
      const id = stack.pop()!;
      for (const e of items) {
        if (e.kind === "folder" && e.id && e.folder_id === id && !descendants.has(e.id)) {
          descendants.add(e.id);
          stack.push(e.id);
        }
      }
    }
  }
  return items.filter((e) => e.kind === "folder" && e.is_owner && e.key !== key && e.id && !descendants.has(e.id));
}

/** Whether an entry can go into folders: your own playlists and folders, and every Blend you're in (each person has folders of their own). Every entry can be reordered. */
export function canNest(e: Pick<LibraryEntry, "kind" | "is_owner">): boolean {
  if (e.kind === "blend") return true;
  return e.is_owner && (e.kind === "playlist" || e.kind === "smart_playlist" || e.kind === "folder");
}

export type DropWhere = "before" | "after" | "inside";

/**
 * The move for dropping `source` on `target` in custom order, or null where it can't go.
 * - Next to a pinned entry: among the pins (pinning it when it wasn't pinned).
 * - Next to an unpinned entry: among its siblings (unpinning it when it was pinned); into that entry's folder when
 *   the source can go into folders, while other entries only sit at the top level.
 * - Inside a folder: your own playlists and folders, and Blends.
 */
export function dropMove(source: LibraryEntry, target: LibraryEntry, where: DropWhere): LibraryMove | null {
  if (source.key === target.key) return null;
  if (where === "inside") {
    if (target.kind !== "folder" || !target.is_owner || !target.id || !canNest(source) || (source.folder_id ?? null) === target.id) return null;
    if (source.kind === "folder" && folderChoices([source, target], source.key).length === 0) return null;
    return { key: source.key, folder_id: target.id };
  }
  const rel = where === "before" ? { before: target.key } : { after: target.key };
  if (target.pinned) return source.pinned ? { key: source.key, ...rel } : { key: source.key, pinned: true, ...rel };
  const base: LibraryMove = { key: source.key, ...rel, ...(source.pinned ? { pinned: false } : {}) };
  const targetFolder = target.folder_id ?? null;
  if (targetFolder === (source.folder_id ?? null)) return base;
  return canNest(source) ? { ...base, folder_id: targetFolder } : null;
}

/**
 * The list as it will be after `move`, to show a move at once (the server's answer replaces it): the entry goes next to
 * `before`/`after`, or to the end of its new folder or group; `pinned` and `folder_id` change when sent. The tree is
 * built from relative order, so placing it next to its reference in the flat list is enough. Unknown references
 * leave the list as it is.
 */
export function applyMove(items: LibraryEntry[], move: LibraryMove): LibraryEntry[] {
  const source = items.find((e) => e.key === move.key);
  if (!source) return items;
  const moved: LibraryEntry = {
    ...source,
    ...(move.pinned !== undefined ? { pinned: move.pinned } : {}),
    ...("folder_id" in move ? { folder_id: move.folder_id ?? null } : {}),
  };
  const rest = items.filter((e) => e.key !== move.key);
  let index: number;
  if (move.before) index = rest.findIndex((e) => e.key === move.before);
  else if (move.after) {
    const at = rest.findIndex((e) => e.key === move.after);
    index = at < 0 ? -1 : at + 1;
  } else if (moved.pinned) {
    // Into the pinned group without a neighbour: after the last pin.
    index = rest.reduce((last, e, i) => (e.pinned ? i + 1 : last), 0);
  } else index = rest.length;
  if (index < 0) return items;
  return [...rest.slice(0, index), moved, ...rest.slice(index)];
}

/** The Your Library entry a playback context is (what's playing came from it), or null: `playlist:<id>`, `liked`… */
export function contextKey(context: { type: string; id: string | null } | null | undefined): string | null {
  if (!context) return null;
  if (context.type === "liked") return "liked";
  return context.id && ["playlist", "blend", "album", "artist", "genre"].includes(context.type) ? `${context.type}:${context.id}` : null;
}

/** The move for dropping an unpinned entry on the "pin" area: pinned, first. */
export function pinMove(source: LibraryEntry, items: LibraryEntry[]): LibraryMove | null {
  if (source.pinned) return null;
  const first = items.find((e) => e.pinned && e.key !== source.key);
  return first ? { key: source.key, pinned: true, before: first.key } : { key: source.key, pinned: true };
}

/** "48 min" or "1 h 12 min". */
export function lengthLabel(ms: number): string {
  const minutes = Math.round(ms / 60_000);
  if (ms < 60_000) return `${Math.max(1, Math.round(ms / 1000))} s`;
  const h = Math.floor(minutes / 60);
  return h > 0 ? `${h} h ${minutes % 60} min` : `${minutes} min`;
}

const KIND_LABELS: Record<string, string> = { divider: "Divider", liked: "Playlist", playlist: "Playlist", smart_playlist: "Smart playlist", blend: "Blend", folder: "Folder", album: "Album", artist: "Artist", genre: "Genre", page: "Shortcut", wishlist: "Wishlist", visualizer: "Visualizer preset" };

/** The second line of an entry: its kind, then the server's subtitle (without saying the kind twice). */
export function entrySubtitle(e: Pick<LibraryEntry, "kind" | "subtitle" | "creator">): string {
  const kind = KIND_LABELS[e.kind] ?? "";
  const rest = e.subtitle ?? e.creator;
  if (!rest) return kind;
  if (!kind || rest === kind || rest.startsWith(`${kind} · `)) return rest;
  return `${kind} · ${rest}`;
}

/** Expanded and detailed rows: year, track count, total length, description and last played. */
export function entryDetails(e: LibraryEntry, formatDate: (iso: string) => string = (iso) => new Date(iso).toLocaleDateString()): string[] {
  const parts: string[] = [];
  if (e.kind === "album" && e.year) parts.push(String(e.year));
  if (e.track_count !== null && e.track_count !== undefined) parts.push(`${e.track_count.toLocaleString("en-US")} track${e.track_count === 1 ? "" : "s"}`);
  if ((e.kind === "album" || e.kind === "playlist" || e.kind === "smart_playlist") && e.duration_ms) parts.push(lengthLabel(e.duration_ms));
  if (e.description) parts.push(e.description);
  if (e.last_played_at) parts.push(`played ${formatDate(e.last_played_at)}`);
  return parts;
}

/** Downloads: what this device has saved, among what the server says can be kept offline. */
export function filterDownloads(items: LibraryEntry[], offlineKeys: Set<string>): LibraryEntry[] {
  return items.filter((e) => offlineKeys.has(e.key));
}

export const FILTERS: { value: LibraryFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "playlists", label: "Playlists" },
  { value: "albums", label: "Albums" },
  { value: "artists", label: "Artists" },
  { value: "genres", label: "Genres" },
  { value: "folders", label: "Folders" },
  { value: "downloads", label: "Downloads" },
  { value: "smart", label: "Smart playlists" },
];

export const SORTS: { value: LibrarySort; label: string }[] = [
  { value: "custom", label: "Custom order" },
  { value: "recent_played", label: "Recently played" },
  { value: "recent_added", label: "Recently added" },
  { value: "alphabetical", label: "Alphabetical" },
  { value: "creator", label: "Creator" },
  { value: "most_played", label: "Most played" },
];

// --- destinations -------------------------------------------------------------------------------------------------

/** Server destination ids → this app's routes. Ids not listed here aren't shown. */
export const DESTINATION_ROUTES: Record<string, string> = {
  albums: "/albums",
  artists: "/artists",
  tracks: "/library?tab=tracks",
  playlists: "/playlists",
  versions: "/versions",
  "version-review": "/library/version-review",
  "missing-originals": "/library/missing-originals",
  // Phase 35 (Sonara Collections)
  collections: "/collections",
  // Phase 36 (Sonara Quality)
  quality: "/quality",
  // Phase 37 (Sonara Watch)
  watch: "/watch",
  // Phase 38 (Sonara Migration)
  migration: "/migration",
  // Phase 40: Sonara Vault (its recycle bin and revisions are for everyone with vault.use)
  vault: "/vault",
  // Phase 41: Sonara Time Machine (hidden by the server while Time Machine is off for the server or the person)
  "time-machine": "/time-machine",
  // Phase 42: Sonara Blend (hidden by the server while Blend is off)
  blends: "/blends",
  compilations: "/compilations",
  discover: "/discover",
  history: "/recent",
  // Phase 43: Sonara Insights (the server calls it Statistics while Insights is off, and `/insights` then goes to `/stats`)
  statistics: "/insights",
  rewind: "/rewind",
  // Phase 44: Sonara Visualizer (hidden by the server while it's off for the server or the person)
  visualizer: "/visualizer",
  genres: "/genres",
  "smart-playlists": "/smart-playlists",
  imports: "/imports",
  downloads: "/downloads",
  subscriptions: "/imports?tab=subscriptions",
  inbox: "/library/inbox",
  quarantine: "/library/inbox?tab=quarantine",
  recognition: "/library/recognition",
  duplicates: "/library/duplicates",
  metadata: "/library?tab=tracks",
  review: "/review",
  "video-review": "/library/videos",
  "settings-playback": "/settings/playback",
  "settings-appearance": "/settings/appearance",
  "settings-integrations": "/settings/integrations",
  "settings-developer": "/settings/developer",
  "settings-widgets": "/settings/developer#widgets",
  "settings-privacy": "/settings/privacy",
  "settings-devices": "/settings/devices",
  "settings-notifications": "/settings/notifications",
  "settings-workspace": "/settings/workspace",
  "admin-users": "/settings/users",
  "admin-storage": "/settings/system",
  "admin-workers": "/settings/system",
  "admin-library": "/settings/library",
  "admin-scheduling": "/settings/server?tab=background",
  "admin-logs": "/settings/audit",
  // Phase 40: backups moved to the Vault center
  "admin-backups": "/vault",
  "admin-security": "/settings/sso",
  "admin-modules": "/settings/modules",
  // Phase 26 destinations
  "admin-themes": "/settings/themes",
  templates: "/templates",
  "settings-event-webhooks": "/settings/developer#event-webhooks",
  // Phase 29 (Sonara Flow), when the server lists them
  flow: "/flow",
  "flow-approvals": "/flow/approvals",
  "admin-flow": "/settings/flow",
};

export function destinationRoute(id: string | null | undefined): string | null {
  return id ? (DESTINATION_ROUTES[id] ?? null) : null;
}

/** Destinations this app can open, in the server's order (unknown ids dropped). */
export function routableDestinations(items: Destination[], group?: string): (Destination & { href: string })[] {
  return items.filter((d) => (!group || d.group === group) && DESTINATION_ROUTES[d.id]).map((d) => ({ ...d, href: DESTINATION_ROUTES[d.id] }));
}

/** Where a library entry opens. */
export function entryHref(e: Pick<LibraryEntry, "kind" | "id" | "destination"> & { key?: string }): string | null {
  switch (e.kind) {
    case "liked":
      return "/liked";
    case "playlist":
    case "smart_playlist":
      return e.id ? `/playlists/${e.id}` : null;
    case "blend": // Phase 42
      return e.id ? `/blends/${e.id}` : null;
    case "album":
      return e.id ? `/albums/${e.id}` : null;
    case "artist":
      return e.id ? `/artists/${e.id}` : null;
    case "genre":
      return e.id ? `/genres/${e.id}` : null;
    case "page":
      return destinationRoute(e.destination?.id);
    case "module":
      return moduleKeyHref(e.key);
    case "wishlist":
      return "/wishlist";
    case "collection": // Phase 35: a collection pinned from its page
      return e.id ? `/collections/${e.id}` : null;
    case "visualizer": {
      // Phase 44: a pinned preset. Its key names it ("visualizer:builtin:aurora"); one of Sonara's own has no id.
      const ref = readPresetRef(e.key?.slice("visualizer:".length));
      return ref ? presetHref(ref) : null;
    }
    default:
      return null;
  }
}

// --- layouts ------------------------------------------------------------------------------------------------------

export const LEFT_WIDTH = { min: 72, max: 720 } as const;
export const RIGHT_WIDTH = { min: 260, max: 640 } as const;
/** Screens with room for the side panel beside the page. On smaller ones it's a sheet over the page (phones have none). */
export const PANEL_BESIDE = "(min-width: 1024px)";

/** Default widths per mode, used when switching modes. */
export const MODE_WIDTHS: Record<WorkspaceLayout["left"]["mode"], number> = { collapsed: 72, compact: 240, standard: 300, expanded: 440 };

export function clamp(n: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, Math.round(Number.isFinite(n) ? n : min)));
}

/** The mode a dragged width falls into (collapsing below 140 px). */
export function modeForWidth(width: number): WorkspaceLayout["left"]["mode"] {
  if (width < 140) return "collapsed";
  if (width < 270) return "compact";
  if (width < 400) return "standard";
  return "expanded";
}

type DeepPartial<T> = { [K in keyof T]?: T[K] extends object ? DeepPartial<T[K]> : T[K] };

/** Deep-merges a partial layout (like the server's PATCH) and keeps widths within range. */
export function mergeLayout(base: WorkspaceLayout, patch: DeepPartial<WorkspaceLayout>): WorkspaceLayout {
  const next: WorkspaceLayout = {
    ...base,
    ...patch,
    left: { ...base.left, ...(patch.left ?? {}) } as WorkspaceLayout["left"],
    right: { ...base.right, ...(patch.right ?? {}) } as WorkspaceLayout["right"],
  };
  next.left.width = clamp(next.left.width, LEFT_WIDTH.min, LEFT_WIDTH.max);
  next.right.width = clamp(next.right.width, RIGHT_WIDTH.min, RIGHT_WIDTH.max);
  return next;
}

export const DEFAULT_LAYOUT: WorkspaceLayout = {
  left: { style: "library", mode: "standard", view: "list", width: 300 },
  right: { open: false, view: "now_playing", module_panel: null, width: 340 },
  player: "bar",
  density: "comfortable",
  home: "default",
};

/** The sidebar style of a layout: `simple`, or the Your Library sidebar for anything else (older layouts have none). */
export function sidebarStyle(layout: Pick<WorkspaceLayout, "left"> | null | undefined): WorkspaceLayout["left"]["style"] {
  return layout?.left?.style === "simple" ? "simple" : "library";
}

export const SIDEBAR_STYLES: { value: WorkspaceLayout["left"]["style"]; label: string; description: string }[] = [
  { value: "library", label: "Your Library", description: "Playlists, albums, artists and shortcuts with artwork, filters, sorting, folders and pins." },
  { value: "simple", label: "Simple", description: "The main pages, then your playlists as a plain list of names." },
];

// --- mobile tabs --------------------------------------------------------------------------------------------------

export const MOBILE_TABS: Record<string, { label: string; href: string | null }> = {
  home: { label: "Home", href: "/" },
  search: { label: "Search", href: "/search" },
  discover: { label: "Discover", href: "/discover" },
  library: { label: "Library", href: "/your-library" },
  now_playing: { label: "Now Playing", href: null },
  rewind: { label: "Rewind", href: "/rewind" },
  statistics: { label: "Insights", href: "/insights" }, // or Statistics: `useStatisticsPlace()`
  history: { label: "History", href: "/recent" },
  management: { label: "Manage", href: "/manage" },
};

export const DEFAULT_MOBILE_TABS = ["home", "search", "discover", "library"];

export function mobileTabs(tabs: string[] | undefined): string[] {
  const valid = (tabs ?? DEFAULT_MOBILE_TABS).filter((t) => t in MOBILE_TABS);
  return valid.length >= 2 ? valid.slice(0, 5) : DEFAULT_MOBILE_TABS;
}

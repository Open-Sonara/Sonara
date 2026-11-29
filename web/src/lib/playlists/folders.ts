/**
 * Where a new playlist goes (imports and subscriptions): the top level, one of your folders, a folder by name
 * (found, or made when the playlist is), or a folder guessed from the playlist's own name.
 */
import type { PlaylistFolder } from "@/lib/api/types";

export type FolderTarget = { kind: "none" } | { kind: "existing"; id: string } | { kind: "new"; name: string };
/** "auto" sorts each playlist by its name: "December 2026 Playlist" → "2026 Playlist". */
export type FolderChoice = FolderTarget | { kind: "auto" };

export const NO_FOLDER: FolderTarget = { kind: "none" };

const MONTH = String.raw`(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?`;
const GAP = String.raw`[\s,./_–—-]*`;
const YEAR = String.raw`(?:19|20)\d{2}`;
const MONTH_YEAR = new RegExp(String.raw`\b${MONTH}${GAP}(${YEAR})(?!\d)`, "i");
const YEAR_MONTH = new RegExp(String.raw`\b(${YEAR})${GAP}${MONTH}(?![a-z])`, "i");
const EDGES = /^[\s,./_–—-]+|[\s,./_–—-]+$/g;

/**
 * The folder a playlist named after a month belongs in: the name without the month, so
 * "December 2026 Playlist" and "Nov 2026 Playlist" both go into "2026 Playlist". Null when the name has no month
 * next to a year.
 */
export function folderNameFor(playlistName: string): string | null {
  const name = playlistName.trim();
  const pattern = MONTH_YEAR.test(name) ? MONTH_YEAR : YEAR_MONTH.test(name) ? YEAR_MONTH : null;
  if (!pattern) return null;
  const folder = name.replace(pattern, "$1").replace(/\s+/g, " ").replace(EDGES, "");
  return folder ? folder.slice(0, 100) : null;
}

/** Folders in sidebar order (each followed by its sub-folders). */
export function orderedFolders(folders: PlaylistFolder[]): PlaylistFolder[] {
  const children = new Map<string | null, PlaylistFolder[]>();
  for (const folder of folders) {
    const parent = folder.parent_id && folders.some((f) => f.id === folder.parent_id) ? folder.parent_id : null;
    children.set(parent, [...(children.get(parent) ?? []), folder]);
  }
  const out: PlaylistFolder[] = [];
  const walk = (parent: string | null) => {
    for (const folder of (children.get(parent) ?? []).sort((a, b) => (a.position < b.position ? -1 : a.position > b.position ? 1 : 0))) {
      out.push(folder);
      walk(folder.id);
    }
  };
  walk(null);
  return out;
}

/** One of your folders with this name (any case), preferring a top-level one. */
export function findFolder(name: string, folders: PlaylistFolder[]): PlaylistFolder | undefined {
  const wanted = name.trim().toLocaleLowerCase();
  if (!wanted) return undefined;
  return orderedFolders(folders)
    .filter((f) => f.name.trim().toLocaleLowerCase() === wanted)
    .sort((a, b) => a.depth - b.depth)[0];
}

/** Where one playlist goes for a choice (a named folder that already exists is used, not made twice). */
export function targetFor(choice: FolderChoice, playlistName: string, folders: PlaylistFolder[]): FolderTarget {
  if (choice.kind === "existing") return folders.some((f) => f.id === choice.id) ? choice : NO_FOLDER;
  const name = choice.kind === "new" ? choice.name.trim() : choice.kind === "auto" ? folderNameFor(playlistName) : null;
  if (!name) return NO_FOLDER;
  const existing = findFolder(name, folders);
  return existing ? { kind: "existing", id: existing.id } : { kind: "new", name };
}

/** The request fields for a target (`folder_id` or `folder_name`). */
export function folderFields(target: FolderTarget): { folder_id?: string; folder_name?: string } {
  if (target.kind === "existing") return { folder_id: target.id };
  if (target.kind === "new") return { folder_name: target.name };
  return {};
}

/** The folder's name, or null for the top level. */
export function folderLabel(target: FolderTarget, folders: PlaylistFolder[]): string | null {
  if (target.kind === "existing") return folders.find((f) => f.id === target.id)?.name ?? null;
  return target.kind === "new" ? target.name : null;
}

/** The target an import remembers (`folder_id` or `folder_name`), checked against your folders now. */
export function savedTarget(saved: { folder_id?: string | null; folder_name?: string | null }, folders: PlaylistFolder[]): FolderTarget {
  if (saved.folder_id) return folders.some((f) => f.id === saved.folder_id) ? { kind: "existing", id: saved.folder_id } : NO_FOLDER;
  return saved.folder_name ? targetFor({ kind: "new", name: saved.folder_name }, "", folders) : NO_FOLDER;
}

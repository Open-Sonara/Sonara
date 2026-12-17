import type { MemberRole, Playlist, PlaylistAccess, PlaylistEntry, PlaylistVisibility } from "@/lib/api/types";

/** What the playlist page offers, straight from the server's `access` (never from `is_owner`). */
export interface Affordances {
  canAdd: boolean;
  canReorder: boolean;
  /** Remove any entry. */
  canRemoveAny: boolean;
  /** Remove the entries this user added. */
  canRemoveOwn: boolean;
  /** Rename, describe, move to a folder, delete. */
  canEdit: boolean;
  /** General access and members. */
  canShare: boolean;
  /** The owner and members see the member list. */
  canSeeMembers: boolean;
  /** Members can leave. */
  canLeave: boolean;
  /** Something can change the entries at all (selection checkboxes, toolbar). */
  canChangeEntries: boolean;
}

const NONE: PlaylistAccess = {
  role: "public",
  can_edit: false,
  can_share: false,
  can_add: false,
  can_remove: false,
  can_remove_own: false,
  can_reorder: false,
};

export function playlistAffordances(access: PlaylistAccess | null | undefined): Affordances {
  const a = access ?? NONE;
  const member = a.role === "collaborator" || a.role === "viewer";
  return {
    canAdd: a.can_add,
    canReorder: a.can_reorder,
    canRemoveAny: a.can_remove,
    canRemoveOwn: a.can_remove || a.can_remove_own,
    canEdit: a.can_edit,
    canShare: a.can_share,
    // a playlist a Blend keeps (Phase 42) is for its owner alone: there is no list to see
    canSeeMembers: (a.role === "owner" && a.can_share) || member,
    canLeave: member,
    canChangeEntries: a.can_reorder || a.can_remove || a.can_remove_own,
  };
}

/** Whether this user may remove one entry: any entry, or only the ones they added. */
export function canRemoveEntry(a: Affordances, entry: Pick<PlaylistEntry, "added_by">, meId: string | null | undefined): boolean {
  if (a.canRemoveAny) return true;
  return a.canRemoveOwn && Boolean(meId) && entry.added_by === meId;
}

/** The subset of `ids` this user may remove. */
export function removableIds(a: Affordances, entries: Pick<PlaylistEntry, "id" | "added_by">[], ids: string[], meId: string | null | undefined): string[] {
  const wanted = new Set(ids);
  return entries.filter((e) => wanted.has(e.id) && canRemoveEntry(a, e, meId)).map((e) => e.id);
}

/** Header badges: "Collaborative", "Shared" / "Everyone", "Shared by {owner}". */
export function playlistBadges(playlist: Pick<Playlist, "collaborative" | "visibility" | "is_owner" | "owner">): string[] {
  const badges: string[] = [];
  if (playlist.collaborative) badges.push("Collaborative");
  if (playlist.visibility === "shared") badges.push("Shared");
  if (playlist.visibility === "authenticated") badges.push("Everyone");
  if (!playlist.is_owner) badges.push(`Shared by ${personName(playlist.owner)}`);
  return badges;
}

export function personName(person: { display_name?: string | null; username?: string | null } | null | undefined): string {
  return person?.display_name?.trim() || person?.username || "Someone";
}

/** Two-letter initials for an avatar ("Sam Rivera" → "SR", "zoey" → "ZO"). */
export function initials(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "?";
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return (words[0][0] + words[words.length - 1][0]).toUpperCase();
}

export type GeneralAccess = PlaylistVisibility;

export const GENERAL_ACCESS: { value: GeneralAccess; label: string; description: string }[] = [
  { value: "private", label: "Only you", description: "Nobody else can open it." },
  { value: "shared", label: "People you add", description: "Only the people listed below can open it." },
  { value: "authenticated", label: "Everyone on this server", description: "Every signed-in user can open and duplicate it. People you add keep their roles." },
];

/** Smart, source-managed and snapshot (Phase 37: a dated copy of Release Radar) playlists are filled by Sonara, so they can only be shared to view. */
export function viewOnlySharing(kind: string): boolean {
  return kind === "smart" || kind === "source_managed" || kind === "snapshot";
}

export function roleOptions(kind: string): { value: MemberRole; label: string }[] {
  return viewOnlySharing(kind)
    ? [{ value: "viewer", label: "Can view" }]
    : [
        { value: "viewer", label: "Can view" },
        { value: "collaborator", label: "Can edit" },
      ];
}

/** A plain note under "General access" when the choice hides the playlist from its members. */
export function generalAccessNote(visibility: GeneralAccess, memberCount: number): string | null {
  if (visibility === "private" && memberCount > 0) {
    return memberCount === 1
      ? "The person you added stays on the list but can’t open the playlist until you share it again."
      : `The ${memberCount} people you added stay on the list but can’t open the playlist until you share it again.`;
  }
  if (visibility === "shared" && memberCount === 0) return "Add people below. Until then, only you can open it.";
  return null;
}

/** Sidebar and library groups: yours (folders untouched), shared with you, and others' public playlists. */
export function groupPlaylists<P extends Pick<Playlist, "is_owner" | "access">>(playlists: P[]): { own: P[]; shared: P[]; others: P[] } {
  const own: P[] = [];
  const shared: P[] = [];
  const others: P[] = [];
  for (const p of playlists) {
    if (p.is_owner || p.access?.role === "owner") own.push(p);
    else if (p.access?.role === "collaborator" || p.access?.role === "viewer") shared.push(p);
    else others.push(p);
  }
  return { own, shared, others };
}

/** Playlists the user can add tracks to (for "Add to playlist" menus). */
export function addablePlaylists<P extends Pick<Playlist, "id" | "access" | "kind">>(playlists: P[], exceptId?: string): P[] {
  return playlists.filter((p) => p.access?.can_add && p.id !== exceptId);
}

export const MAX_MERGE_SOURCES = 20;

/** Merged playlists can be deleted afterwards only when you own every one and none is source-managed or kept by a Blend (deleting that one also turns the Blend's switch off). */
export function canDeleteMergedSources(sources: Pick<Playlist, "is_owner" | "kind">[]): boolean {
  return sources.length > 0 && sources.every((p) => p.is_owner && p.kind !== "source_managed" && p.kind !== "blend");
}

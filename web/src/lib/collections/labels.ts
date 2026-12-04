/** Sonara Collections (Phase 35): words for kinds, states and numbers, and who may do what. */
import type { User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import type { CollectionAccess, CollectionKind, CollectionScope, CollectionState, CollectionStats } from "./types";

export const KIND_LABELS: Record<string, string> = {
  artist: "Artist discography",
  release: "Album",
  release_group: "Monitored release",
  recording_set: "Recording set",
  version_set: "Versions",
  video_set: "Music videos",
  dynamic: "Rule-based",
  custom: "Custom",
};

export const KIND_DESCRIPTIONS: Record<string, string> = {
  artist: "An artist’s releases, from the catalog and your library.",
  release: "One album and its tracklist.",
  release_group: "A release you follow, with the edition you prefer.",
  recording_set: "Recordings you pick: by hand, from an import or a workflow.",
  version_set: "Covers, remixes, nightcore and other versions.",
  video_set: "Music videos of recordings you own.",
  dynamic: "Whatever matches a set of rules, kept up to date.",
  custom: "Your own collection of recordings, with notes.",
};

/**
 * Kinds the "New collection" dialog can make on its own. The others need an artist, album, release or rules picked
 * first; their builders add them here with their pickers (contracts.md "Web").
 */
export const CREATABLE_KINDS: CollectionKind[] = ["recording_set", "custom", "release"];

export function kindLabel(kind: CollectionKind): string {
  if (KIND_LABELS[kind]) return KIND_LABELS[kind];
  if (kind.startsWith("module:")) return "From a module";
  return kind.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}

export const STATE_LABELS: Record<CollectionState, string> = { active: "Active", paused: "Paused", archived: "Archived" };
export const SCOPE_LABELS: Record<CollectionScope, string> = { personal: "Private", shared: "Shared", system: "For everyone" };
export const ACCESS_LABELS: Record<CollectionAccess, string> = { owner: "Yours", manage: "You manage it", edit: "You can edit it", view: "View only" };

/** "86.67 %", or "Not applicable" when nothing is eligible (never a misleading 100 %). */
export function completionText(stats: Pick<CollectionStats, "completion" | "provisional">): string {
  if (stats.completion === null) return "Not applicable";
  const value = Number.isInteger(stats.completion) ? String(stats.completion) : stats.completion.toFixed(2).replace(/\.?0+$/, "");
  return `${value} %${stats.provisional ? " (provisional)" : ""}`;
}

/** "13 of 15 recordings", or what's missing when nothing is eligible. */
export function countsText(stats: Pick<CollectionStats, "eligible" | "satisfied">): string {
  if (stats.eligible === 0) return "No requirements yet";
  return `${stats.satisfied.toLocaleString("en-US")} of ${stats.eligible.toLocaleString("en-US")} recordings`;
}

export const canEditCollection = (access: CollectionAccess) => access === "owner" || access === "manage" || access === "edit";
export const canManageCollection = (access: CollectionAccess) => access === "owner" || access === "manage";

export function canUseCollections(user: Pick<User, "permissions"> | null | undefined): boolean {
  return hasPermission(user, "collections.use") || hasPermission(user, "collections.manage");
}

export function canManageCollections(user: Pick<User, "permissions"> | null | undefined): boolean {
  return hasPermission(user, "collections.manage");
}

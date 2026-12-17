/**
 * Sonara Blend (Phase 42): the pages of the Blend center and the tabs of one Blend (decisions §16), and who builds each.
 * A page is listed only once it works: W1 turns its pages on in `built/w1.ts`, W2 in `built/w2.ts`, W3 in `built/w3.ts`
 * (never this file), so nothing unbuilt is ever shown.
 *
 *   Center    Blends                  /blends                        W1 (the foundation's first version)
 *             Invitations             /blends/invitations            W1
 *             My taste                /blends/taste                  W3
 *             Settings                /blends/settings               W1 (preferences; the server's settings for administrators)
 *   A Blend   Overview                /blends/[id]                   W1 (the foundation's first version)
 *             Playlist                /blends/[id]/playlist          W2
 *             Participants            /blends/[id]/participants      W1
 *             Musical compatibility   /blends/[id]/compatibility     W3
 *             Discoveries             /blends/[id]/discoveries       W2
 *             Votes and suggestions   /blends/[id]/votes             W2
 *             History                 /blends/[id]/history           W3 (evolution, Blend Rewind, Time Machine)
 *             Challenges              /blends/[id]/challenges        W3
 *             Collections             /blends/[id]/collections       W2
 *             Settings                /blends/[id]/settings          W1
 *             My privacy              /blends/[id]/privacy           W1
 *   Without a tab: /blends/new (W1) and /blends/join/[token] (W1).
 *
 * The whole center needs `library.stream`; what someone may do in a Blend is `access` in the server's answer. Pages of the
 * center live in `app/(app)/blends/(center)/`, pages of one Blend in `app/(app)/blends/[id]/`.
 * Not desktop-synced; no `next/*` imports.
 */
import type { User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import { BUILT as W1 } from "./built/w1";
import { BUILT as W2 } from "./built/w2";
import { BUILT as W3 } from "./built/w3";
import type { BlendDetail } from "./types";

export type BlendPageKey = keyof typeof W1 | keyof typeof W2 | keyof typeof W3;

export interface BlendSection {
  key: BlendPageKey;
  href: string;
  label: string;
  owner: "W1" | "W2" | "W3";
}

export interface BlendTab {
  key: BlendPageKey;
  /** Behind `/blends/<id>` ("" for the overview). */
  path: string;
  label: string;
  owner: "W1" | "W2" | "W3";
  /** Whether there is anything to show for this person in this Blend (left out: always). */
  show?: (blend: BlendDetail) => boolean;
}

export const BLENDS_HOME = "/blends";

export const BLEND_SECTIONS: readonly BlendSection[] = [
  { key: "blends", href: BLENDS_HOME, label: "Blends", owner: "W1" },
  { key: "invitations", href: "/blends/invitations", label: "Invitations", owner: "W1" },
  { key: "taste", href: "/blends/taste", label: "My taste", owner: "W3" },
  { key: "settings", href: "/blends/settings", label: "Settings", owner: "W1" },
];

const several = (blend: BlendDetail) => blend.participants > 1;

export const BLEND_TABS: readonly BlendTab[] = [
  { key: "overview", path: "", label: "Overview", owner: "W1" },
  { key: "playlist", path: "/playlist", label: "Playlist", owner: "W2" },
  { key: "participants", path: "/participants", label: "Participants", owner: "W1" },
  { key: "compatibility", path: "/compatibility", label: "Musical compatibility", owner: "W3", show: several },
  { key: "discoveries", path: "/discoveries", label: "Discoveries", owner: "W2", show: (b) => b.has_playlist },
  { key: "votes", path: "/votes", label: "Votes and suggestions", owner: "W2", show: (b) => b.settings.voting.enabled || b.access.suggest || b.access.approve },
  { key: "history", path: "/history", label: "History", owner: "W3", show: (b) => b.has_playlist },
  { key: "challenges", path: "/challenges", label: "Challenges", owner: "W3", show: (b) => several(b) && b.has_playlist },
  { key: "collections", path: "/collections", label: "Collections", owner: "W2" },
  { key: "blendSettings", path: "/settings", label: "Settings", owner: "W1", show: (b) => b.access.configure || b.access.delete },
  { key: "privacy", path: "/privacy", label: "My privacy", owner: "W1", show: (b) => b.role !== "viewer" },
];

/** The pages that work on this build. */
export const BUILT_PAGES: ReadonlySet<BlendPageKey> = new Set(
  Object.entries({ ...W1, ...W2, ...W3 })
    .filter(([, on]) => on)
    .map(([key]) => key as BlendPageKey),
);

/** Whether a page is built (for links into it from other pages). */
export function blendPageBuilt(key: BlendPageKey, built: ReadonlySet<BlendPageKey> = BUILT_PAGES): boolean {
  return built.has(key);
}

/** Whether someone may open Blends at all (being invited, looking and voting need no more than `library.stream`). */
export function canUseBlends(user: Pick<User, "permissions"> | null | undefined): boolean {
  return hasPermission(user, "library.stream");
}

/** The center's pages to list for a person, in order. */
export function visibleBlendSections(user: Pick<User, "permissions"> | null | undefined, built: ReadonlySet<BlendPageKey> = BUILT_PAGES): BlendSection[] {
  return canUseBlends(user) ? BLEND_SECTIONS.filter((s) => built.has(s.key)) : [];
}

/** The tabs of a Blend for the person it was fetched for, in order. */
export function visibleBlendTabs(blend: BlendDetail, built: ReadonlySet<BlendPageKey> = BUILT_PAGES): BlendTab[] {
  return BLEND_TABS.filter((t) => built.has(t.key) && (!t.show || t.show(blend)));
}

export function blendHref(id: string, path = ""): string {
  return `${BLENDS_HOME}/${id}${path}`;
}

/** The href among `hrefs` a path belongs to: the longest that is the path or above it. `home` matches only itself. */
export function activeBlendHref(pathname: string, hrefs: readonly string[], home: string): string | null {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
  if (path === home) return hrefs.includes(home) ? home : null;
  return hrefs.filter((h) => h !== home && (path === h || path.startsWith(`${h}/`))).sort((a, b) => b.length - a.length)[0] ?? null;
}

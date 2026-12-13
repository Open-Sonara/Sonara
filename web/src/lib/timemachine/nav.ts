/**
 * Sonara Time Machine (Phase 41): the center's sections (decisions §15), grouped, and who builds each. A section is
 * listed only once its page works: W1 turns its pages on in `built/w1.ts`, W2 in `built/w2.ts`, W3 in `built/w3.ts`
 * (never this file), so nothing unbuilt is ever shown.
 *
 *   Explore       Overview              /time-machine                   W1 (the foundation's first version)
 *                 On This Day           /time-machine/on-this-day       W1
 *                 Timeline              /time-machine/timeline          W1
 *                 Sessions              /time-machine/sessions          W1
 *   Listen again  Soundtracks           /time-machine/soundtracks       W1
 *                 Forgotten favorites   /time-machine/forgotten         W2
 *                 First known listens   /time-machine/first-listens     W2
 *                 Artists               /time-machine/artists           W2  (an artist's journey: /time-machine/artists/[id])
 *                 Missing recordings    /time-machine/missing           W2
 *   Back then     Historical playlists  /time-machine/playlists         W2  (vault.use: playlist versions are Vault's)
 *                 Historical library    /time-machine/library           W2  (its recovery points: also vault.use)
 *                 Historical Rewind     /time-machine/rewind            W2
 *   Your story    Listening eras        /time-machine/eras              W3
 *                 Taste evolution       /time-machine/evolution         W3
 *                 Life chapters         /time-machine/chapters          W3
 *                 Memories              /time-machine/memories          W3
 *   More          Shared with me        /time-machine/shared            W3
 *                 Settings              /time-machine/settings          W1
 *
 * The whole center needs `library.stream`. Not desktop-synced; no `next/*` imports.
 */
import type { Permission, User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import { BUILT as W1 } from "./built/w1";
import { BUILT as W2 } from "./built/w2";
import { BUILT as W3 } from "./built/w3";

export type TimeMachinePageKey = keyof typeof W1 | keyof typeof W2 | keyof typeof W3;
export type TimeMachineGroup = "explore" | "listen" | "then" | "story" | "more";

export interface TimeMachineSection {
  key: TimeMachinePageKey;
  href: string;
  label: string;
  group: TimeMachineGroup;
  owner: "W1" | "W2" | "W3";
  /** Shown only to people who also have this permission (`library.stream` is checked for the whole center). */
  permission?: Permission;
}

export const TIME_MACHINE_HOME = "/time-machine";

export const TIME_MACHINE_GROUP_LABELS: Record<TimeMachineGroup, string> = {
  explore: "Explore",
  listen: "Listen again",
  then: "Back then",
  story: "Your story",
  more: "More",
};

export const TIME_MACHINE_SECTIONS: readonly TimeMachineSection[] = [
  { key: "overview", href: "/time-machine", label: "Overview", group: "explore", owner: "W1" },
  { key: "onThisDay", href: "/time-machine/on-this-day", label: "On This Day", group: "explore", owner: "W1" },
  { key: "timeline", href: "/time-machine/timeline", label: "Timeline", group: "explore", owner: "W1" },
  { key: "sessions", href: "/time-machine/sessions", label: "Sessions", group: "explore", owner: "W1" },
  { key: "soundtracks", href: "/time-machine/soundtracks", label: "Soundtracks", group: "listen", owner: "W1" },
  { key: "forgotten", href: "/time-machine/forgotten", label: "Forgotten favorites", group: "listen", owner: "W2" },
  { key: "firstListens", href: "/time-machine/first-listens", label: "First known listens", group: "listen", owner: "W2" },
  { key: "artists", href: "/time-machine/artists", label: "Artists", group: "listen", owner: "W2" },
  { key: "missing", href: "/time-machine/missing", label: "Missing recordings", group: "listen", owner: "W2" },
  { key: "playlists", href: "/time-machine/playlists", label: "Historical playlists", group: "then", owner: "W2", permission: "vault.use" },
  { key: "library", href: "/time-machine/library", label: "Historical library", group: "then", owner: "W2" },
  { key: "rewind", href: "/time-machine/rewind", label: "Historical Rewind", group: "then", owner: "W2" },
  { key: "eras", href: "/time-machine/eras", label: "Listening eras", group: "story", owner: "W3" },
  { key: "evolution", href: "/time-machine/evolution", label: "Taste evolution", group: "story", owner: "W3" },
  { key: "chapters", href: "/time-machine/chapters", label: "Life chapters", group: "story", owner: "W3" },
  { key: "memories", href: "/time-machine/memories", label: "Memories", group: "story", owner: "W3" },
  { key: "shared", href: "/time-machine/shared", label: "Shared with me", group: "more", owner: "W3" },
  { key: "settings", href: "/time-machine/settings", label: "Settings", group: "more", owner: "W1" },
];

/** The pages that work on this build (`built/w1.ts`, `built/w2.ts`, `built/w3.ts`). */
export const BUILT_PAGES: ReadonlySet<TimeMachinePageKey> = new Set(
  Object.entries({ ...W1, ...W2, ...W3 })
    .filter(([, on]) => on)
    .map(([key]) => key as TimeMachinePageKey),
);

/** Whether a page is built (for links into it from other pages, e.g. a year on the overview → the Timeline). */
export function timeMachinePageBuilt(key: TimeMachinePageKey, built: ReadonlySet<TimeMachinePageKey> = BUILT_PAGES): boolean {
  return built.has(key);
}

/** Whether someone may open Time Machine at all (`library.stream`). */
export function canUseTimeMachine(user: Pick<User, "permissions"> | null | undefined): boolean {
  return hasPermission(user, "library.stream");
}

/** The sections to list for a person: built pages they may open, in the center's order. */
export function visibleTimeMachineSections(user: Pick<User, "permissions"> | null | undefined, built: ReadonlySet<TimeMachinePageKey> = BUILT_PAGES): TimeMachineSection[] {
  if (!canUseTimeMachine(user)) return [];
  return TIME_MACHINE_SECTIONS.filter((s) => built.has(s.key) && (!s.permission || hasPermission(user, s.permission)));
}

/** The visible sections by group, in order; empty groups left out. */
export function groupedTimeMachineSections(sections: readonly TimeMachineSection[]): { group: TimeMachineGroup; label: string; sections: TimeMachineSection[] }[] {
  return (Object.keys(TIME_MACHINE_GROUP_LABELS) as TimeMachineGroup[])
    .map((group) => ({ group, label: TIME_MACHINE_GROUP_LABELS[group], sections: sections.filter((s) => s.group === group) }))
    .filter((g) => g.sections.length > 0);
}

/** Which section a path belongs to (the longest matching href; the overview is `/time-machine` exactly). */
export function activeTimeMachineSection(pathname: string, sections: readonly TimeMachineSection[]): string | null {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
  if (path === TIME_MACHINE_HOME) return sections.some((s) => s.href === TIME_MACHINE_HOME) ? TIME_MACHINE_HOME : null;
  const match = sections
    .filter((s) => s.href !== TIME_MACHINE_HOME && (path === s.href || path.startsWith(`${s.href}/`)))
    .sort((a, b) => b.href.length - a.href.length)[0];
  return match ? match.href : null;
}

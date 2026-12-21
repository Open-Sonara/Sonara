// @vitest-environment node
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { describe, expect, it } from "vitest";
import { SOURCE_PAGES } from "./play-source";

/**
 * Insights (Phase 43) tells where music was started from: each entry of the queue carries its `source`. A call that puts
 * music into the queue says it itself, or the page does (`sourceHere`), or the list around it (`PlaySourceScope`). The calls
 * that don't say it are listed here with the reason, so a new one is a decision and not an oversight.
 */
const ROOT = join(process.cwd(), "src");
const CALL = /\b(playTracks|playNextTracks|addTracksToQueue|setQueue|playNext|addToQueue)\(/g;

const THE_PAGE = "only on pages that say it (its own, or every page it is on)";
const ITS_CONTEXT = "the context says it: a mix, a station, a search, the history, a Blend or Time Machine";
/** File → how many of its calls have no source of their own, and what says it instead. */
const WITHOUT: Record<string, [calls: number, why: string]> = {
  "app/(app)/albums/[id]/page.tsx": [2, THE_PAGE],
  "app/(app)/liked/page.tsx": [1, THE_PAGE],
  "app/(app)/recent/page.tsx": [1, ITS_CONTEXT],
  "components/blend/shared/blend-track-list.tsx": [2, ITS_CONTEXT],
  "components/blend/taste/taste-page.tsx": [1, THE_PAGE],
  "components/discovery/missing-originals.tsx": [1, THE_PAGE],
  "components/discovery/mix-card.tsx": [1, ITS_CONTEXT],
  "components/discovery/radio.tsx": [1, ITS_CONTEXT],
  "components/insights/w3/track-pages.tsx": [2, THE_PAGE],
  "components/rewind/rewind-period.tsx": [1, THE_PAGE],
  "components/search/top-result.tsx": [1, ITS_CONTEXT],
  "components/stats/stat-parts.tsx": [1, THE_PAGE],
  "components/stats/stats-view.tsx": [2, THE_PAGE],
  "components/timemachine/shared/item-list.tsx": [1, ITS_CONTEXT],
  "components/versions/version-pages.tsx": [4, THE_PAGE],
  "components/versions/versions.tsx": [2, "a comparison of two versions opens on any page: where the page says nothing, it isn't known"],
  "lib/blend/items.ts": [1, ITS_CONTEXT],
  "lib/timemachine/items.ts": [1, ITS_CONTEXT],
};

/** Pages of the app that play nothing themselves: what is played there comes from the player, a sidebar or a dialog. */
const SILENT_PAGES = ["/administration", "/flow", "/notifications", "/settings", "/templates", "/vault", "/visualizer"];

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return files(path);
    return /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

/** The arguments of a call that opens at `start` (after its parenthesis), split at the commas between them. */
function args(text: string, start: number): string[] {
  const found: string[] = [];
  let depth = 0;
  let from = start;
  for (let i = start; i < text.length; i++) {
    const c = text[i];
    if ("([{".includes(c)) depth++;
    else if (")]}".includes(c)) {
      if (depth === 0) {
        found.push(text.slice(from, i).trim());
        return found.filter(Boolean);
      }
      depth--;
    } else if (c === "," && depth === 0) {
      found.push(text.slice(from, i).trim());
      from = i + 1;
    }
  }
  throw new Error("a call without an end");
}

function saysItsSource(name: string, given: string[]): boolean {
  if (name === "playTracks" || name === "setQueue") return /\bsource\b/.test(given[2] ?? "");
  return given.length > 1; // playNextTracks(tracks, source) and the like
}

describe("what starts music says where it was started from", () => {
  const without = new Map<string, number>();
  let calls = 0;
  for (const path of files(ROOT)) {
    const name = relative(ROOT, path).split(sep).join("/");
    if (name === "stores/player-store.ts") continue; // where the calls lead
    const text = readFileSync(path, "utf8");
    for (const match of text.matchAll(CALL)) {
      if (/function $/.test(text.slice(0, match.index))) continue; // where it's defined
      calls++;
      if (!saysItsSource(match[1], args(text, match.index + match[0].length))) without.set(name, (without.get(name) ?? 0) + 1);
    }
  }

  it("or is on the list of those whose page or context says it", () => {
    expect(calls).toBeGreaterThan(40);
    expect(Object.fromEntries([...without].sort())).toEqual(Object.fromEntries(Object.entries(WITHOUT).map(([name, [count]]) => [name, count]).sort()));
  });

  it("and every page of the app is one that says it, or plays nothing itself", () => {
    const app = join(ROOT, "app", "(app)");
    const pages = readdirSync(app).filter((name) => statSync(join(app, name)).isDirectory());
    const known = new Set([...SOURCE_PAGES, ...SILENT_PAGES]);
    expect(pages.map((name) => `/${name}`).filter((page) => !known.has(page))).toEqual([]);
  });
});

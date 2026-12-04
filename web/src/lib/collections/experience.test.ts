import { QueryClient } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { HIDEABLE_CARDS, rewindPreferences, toggleHiddenCard } from "@/lib/rewind/rewind";
import { collectionKeys } from "./api";
import { cellName, exportFileName, importBodyFor, moveWidget, stateCounts, visibleWidgets, WIDGETS } from "./experience";
import { collectionShareLine, COLLECTION_INSIGHTS, insightText } from "./insights";
import { collectionEventHandler, staleKeys } from "./realtime";

describe("dashboard widgets", () => {
  it("keeps the chosen order, appends new widgets and leaves hidden ones out", () => {
    expect(visibleWidgets(null)).toEqual([...WIDGETS]);
    expect(visibleWidgets({ widgets: ["milestones", "counters"], hidden: ["recently_discovered"] })).toEqual(["milestones", "counters", "recently_completed", "active_jobs"]);
    expect(visibleWidgets({ widgets: ["nope" as never], hidden: [] })).toEqual([...WIDGETS]);
  });

  it("moves a widget one place and stays inside the list", () => {
    expect(moveWidget([...WIDGETS], "recently_completed", -1).slice(0, 2)).toEqual(["recently_completed", "counters"]);
    expect(moveWidget([...WIDGETS], "counters", -1)).toEqual([...WIDGETS]);
    expect(moveWidget([...WIDGETS], "milestones", 1)).toEqual([...WIDGETS]);
  });
});

describe("import and export", () => {
  it("sends collection files as content and everything else as playlist text", () => {
    const file = JSON.stringify({ format: "sonara-collection", format_version: 1, name: "X", kind: "custom" });
    expect(importBodyFor(file, "x.json")).toEqual({ content: JSON.parse(file) });
    expect(importBodyFor(file, "x.json", "Mine")).toEqual({ content: JSON.parse(file), name: "Mine" });
    expect(importBodyFor('{"name": "playlist", "tracks": []}', "p.json")).toEqual({ text: '{"name": "playlist", "tracks": []}', filename: "p.json" });
    expect(importBodyFor("Artist - Song", "list.txt", "List")).toEqual({ text: "Artist - Song", filename: "list.txt", name: "List" });
    expect(importBodyFor("{ not json", "x.json")).toEqual({ text: "{ not json", filename: "x.json" });
  });

  it("names exports safely", () => {
    const day = new Date("2026-12-04T10:00:00Z");
    expect(exportFileName("Road / trip: 2026", "json", day)).toBe("Road  trip 2026 2026-12-04.sonara-collection.json");
    expect(exportFileName("???", "csv", day)).toBe("collection 2026-12-04.csv");
  });
});

describe("matrix words", () => {
  it("names cells by position, title and state (never colour alone)", () => {
    expect(cellName({ label: "2-5", position: 5, title: "Song", state: "awaiting_acquisition" })).toBe("2-5. Song: Awaiting acquisition");
    expect(cellName({ label: null, position: null, title: null, state: "excluded" })).toBe("Untitled: Excluded");
  });

  it("counts states for the legend", () => {
    const cell = (state: string) => ({ state }) as never;
    expect(stateCounts([{ cells: [cell("owned"), cell("owned"), cell("missing")] }, { cells: [cell("review")] }])).toEqual({ owned: 2, missing: 1, review: 1 });
  });
});

describe("live updates", () => {
  afterEach(() => vi.useRealTimers());

  it("knows which queries an event makes stale", () => {
    expect(staleKeys({ type: "collection.progress", payload: { collection_id: "c1", final: false } })).toEqual([]);
    expect(staleKeys({ type: "collection.progress", payload: { collection_id: "c1", final: true } })).toContainEqual(collectionKeys.jobs("c1"));
    expect(staleKeys({ type: "collection.updated", payload: { collection_id: "c1", change: "stats" } })).toContainEqual(collectionKeys.detail("c1"));
    expect(staleKeys({ type: "collection.updated", payload: { collection_id: "c1", change: "deleted" } })).not.toContainEqual(collectionKeys.detail("c1"));
    expect(staleKeys({ type: "other.thing" })).toEqual([]);
  });

  it("batches refreshes of a burst of events into one round, and applies progress at once", () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    client.setQueryData(collectionKeys.jobs("c1"), { items: [{ id: "j1", state: "queued", progress: null }] });
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    const handler = collectionEventHandler(client, 1000);
    for (let i = 0; i < 50; i++) handler.handle({ type: "collection.updated", payload: { collection_id: "c1", change: "stats" } });
    handler.handle({ type: "collection.progress", payload: { collection_id: "c1", job_id: "j1", progress: 0.4 } });
    expect(client.getQueryData<{ items: { progress: number; state: string }[] }>(collectionKeys.jobs("c1"))?.items[0]).toMatchObject({ progress: 0.4, state: "running" });
    expect(invalidate).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1000);
    const keys = invalidate.mock.calls.map(([arg]) => JSON.stringify((arg as { queryKey: unknown }).queryKey));
    expect(new Set(keys).size).toBe(keys.length); // each key once, however many events
    expect(keys).toContain(JSON.stringify(collectionKeys.detail("c1")));
    handler.resync();
    expect(invalidate).toHaveBeenLastCalledWith({ queryKey: collectionKeys.all });
    handler.stop();
  });
});

describe("Rewind collection insights", () => {
  it("words each insight about collecting, never listening", () => {
    for (const { type } of COLLECTION_INSIGHTS) {
      const text = insightText({ type, count: 2, recordings: 3, total: 4, months: [], examples: [], tracks: [], name: "X", artist: { name: "A" }, genre: "Rock" });
      expect(text, type).not.toBeNull();
      expect(`${text!.title} ${text!.value} ${text!.detail}`.toLowerCase()).not.toMatch(/listen|play/);
    }
    expect(insightText({ type: "collection_albums_completed", count: 1, examples: [{ name: "Blue" }] })).toEqual({ title: "Albums you completed collecting", value: "1 album", detail: "Blue" });
    expect(insightText({ type: "unknown" })).toBeNull();
  });

  it("only adds a share line when there's something and the person asks", () => {
    expect(collectionShareLine([{ type: "collection_albums_completed", count: 3 }])).toBe("3 albums completed collecting");
    expect(collectionShareLine([{ type: "collection_recordings_acquired", count: 1 }])).toBe("1 recording collected");
    expect(collectionShareLine([])).toBeNull();
  });

  it("can be hidden one by one next to the version insights", () => {
    expect(HIDEABLE_CARDS).toContain("collection_top_artist");
    const prefs = { preferences: { rewind: { hidden_cards: ["collection_top_artist", "favorite_remix", "top_track"] } } };
    expect(rewindPreferences(prefs).hiddenCards).toEqual(["collection_top_artist", "favorite_remix"]);
    expect(toggleHiddenCard(["favorite_remix"], "collection_growth", false)).toEqual(["favorite_remix", "collection_growth"]);
  });
});

import { describe, expect, it } from "vitest";
import {
  choosable,
  conflictChange,
  conflictOf,
  duplicateHeaders,
  favoriteThreshold,
  isCsvError,
  libraryKeys,
  mappingOf,
  perPlaylistChange,
  playlistOptions,
  settingsWithMapping,
  smartCompatibility,
  smartOptions,
  sortSummary,
  withOption,
  type CompatibilityRow,
  type CsvFileColumns,
} from "./library";
import { migrationKeys } from "./api";
import type { PlanView, PreviewDocument } from "./types";

const SOURCE = "0193a2b4-0000-7000-8000-000000000001";
const UPLOAD = "0193a2b4-0000-7000-8000-0000000000u1";

function file(over: Partial<CsvFileColumns> = {}): CsvFileColumns {
  return {
    upload_id: UPLOAD,
    name: "Liked Songs.csv",
    delimiter: ",",
    headers: ["Track Name", "Artist Name(s)", "Album Name", "Duration (ms)"],
    preset: { key: "exportify", label: "Exportify" },
    columns: { title: "Track Name", artist: "Artist Name(s)", album: "Album Name", duration: "Duration (ms)" },
    unused: [],
    known_columns: [],
    missing_title: false,
    sample: [{ title: "Midnight City", artist: "M83" }],
    ...over,
  };
}

function plan(over: Partial<Pick<PlanView, "categories" | "playlist_conflict">> = {}): Pick<PlanView, "categories" | "playlist_conflict"> {
  return { categories: { playlists: { enabled: true, options: {} }, smart_playlists: { enabled: true, options: {} } }, playlist_conflict: "separate", ...over };
}

function preview(details: Record<string, unknown>, over: Record<string, unknown> = {}): PreviewDocument {
  return {
    categories: { smart_playlists: { category: "smart_playlists", records: 3, matched: null, unmatched: null, duplicates: null, conflicts: null, unsupported: 1, review: 1, bytes: null, destructive: [], warnings: [], unavailable: null, details, level: "partial", ...over } },
  } as unknown as PreviewDocument;
}

const ROW: CompatibilityRow = { source_id: "upload:1#0", name: "Live", format: "nsp", outcome: "review", mode: "keep", entries: 0, conditions: 2, translated: 1, untranslated: ["comment contains live"], notes: [], can_create_without: true, sort: "play_count", sort_direction: "desc", limit_tracks: 50 };

describe("CSV column mapping", () => {
  it("lists every column, mapped or not, and only headers the file has", () => {
    const mapping = mappingOf(file({ columns: { title: "Track Name", artist: "Gone" } }));
    expect(mapping.title).toBe("Track Name");
    expect(mapping.artist).toBeNull(); // a header the file doesn't have isn't offered
    expect(mapping.isrc).toBeNull();
    expect(Object.keys(mapping)).toHaveLength(14);
  });

  it("warns about a header chosen twice", () => {
    const mapping = { ...mappingOf(file()), album_artist: "Artist Name(s)" };
    expect(duplicateHeaders(mapping)).toEqual(["Artist Name(s)"]);
    expect(duplicateHeaders(mappingOf(file()))).toEqual([]);
  });

  it("saves one file's corrections without losing the source's other settings", () => {
    const mapping = mappingOf(file());
    const other = { title: "Name" };
    const out = settingsWithMapping({ settings: { playlist_folder: "Imported", csv_columns: { other: other } } }, UPLOAD, mapping);
    expect(out.playlist_folder).toBe("Imported");
    expect(out.csv_columns).toEqual({ other, [UPLOAD]: mapping });
    expect(settingsWithMapping({ settings: {} }, UPLOAD, mapping).csv_columns).toEqual({ [UPLOAD]: mapping });
    expect(settingsWithMapping({ settings: { csv_columns: ["bad"] } }, UPLOAD, mapping).csv_columns).toEqual({ [UPLOAD]: mapping });
  });

  it("tells unreadable files apart and keys previews under the source", () => {
    expect(isCsvError({ upload_id: UPLOAD, name: "x.csv", error: "Not a table" })).toBe(true);
    expect(isCsvError(file())).toBe(false);
    expect(libraryKeys.columns(SOURCE).slice(0, migrationKeys.source(SOURCE).length)).toEqual([...migrationKeys.source(SOURCE)]);
  });
});

describe("category options", () => {
  it("reads the server's defaults", () => {
    expect(playlistOptions(undefined)).toEqual({ visibility: "private", folders: true, artwork: true, review_unmatched: true });
    expect(playlistOptions({ visibility: "keep", folders: false, artwork: "no" })).toEqual({ visibility: "keep", folders: false, artwork: true, review_unmatched: true });
    expect(smartOptions({ untranslatable: "nonsense", per_playlist: { a: "exclude", b: "bad" } })).toEqual({ untranslatable: "keep", visibility: "private", per_playlist: { a: "exclude" } });
    expect(favoriteThreshold({ favorite_from_rating_at_least: 4 })).toBe(4);
    expect(favoriteThreshold({ favorite_from_rating_at_least: 7 })).toBeNull();
    expect(favoriteThreshold({ favorite_from_rating_at_least: true })).toBeNull();
    expect(favoriteThreshold(undefined)).toBeNull();
  });

  it("sets an option or removes it to fall back to the default", () => {
    expect(withOption({ a: 1 }, "b", 2)).toEqual({ a: 1, b: 2 });
    expect(withOption({ a: 1, b: 2 }, "b", undefined)).toEqual({ a: 1 });
    expect(withOption(undefined, "b", false)).toEqual({ b: false });
  });
});

describe("playlist conflict mode", () => {
  it("is the category's own mode, else the plan's", () => {
    expect(conflictOf(plan({ playlist_conflict: "merge" }))).toBe("merge");
    expect(conflictOf(plan({ categories: { playlists: { enabled: true, options: {}, conflict: "ask" } } }))).toBe("ask");
  });

  it("changes the plan's mode, and a category's own mode that would win over it", () => {
    expect(conflictChange(plan(), "replace")).toEqual({ playlist_conflict: "replace" });
    const own = plan({ categories: { playlists: { enabled: true, options: { folders: false }, conflict: "ask" }, favorites: { enabled: true, options: {} } } });
    const change = conflictChange(own, "merge");
    expect(change.playlist_conflict).toBe("merge");
    expect(change.categories?.playlists).toEqual({ enabled: true, options: { folders: false } });
    expect(change.categories?.favorites).toEqual({ enabled: true, options: {} });
    // the same mode at both levels needs no categories change
    expect(conflictChange(own, "ask")).toEqual({ playlist_conflict: "ask" });
  });
});

describe("smart playlist compatibility", () => {
  it("reads the table and the counts from the preview", () => {
    const summary = smartCompatibility(preview({ compatibility: [ROW, { source_id: 5 }, { source_id: "x", outcome: "bogus" }], smart: 1, partial: 0, snapshots: 1, review: 1, skipped: 0, failed: 0, complete: true, untranslatable: "exclude" }));
    expect(summary?.rows).toEqual([ROW]);
    expect(summary?.counts).toEqual({ smart: 1, partial: 0, snapshot: 1, review: 1, skip: 0, fail: 0 });
    expect(summary?.total).toBe(3);
    expect(summary?.untranslatable).toBe("exclude");
    expect(summary?.complete).toBe(true);
    expect(smartCompatibility(preview({ complete: false }))?.complete).toBe(false);
  });

  it("is null when the migration doesn't import smart playlists or can't", () => {
    expect(smartCompatibility(null)).toBeNull();
    expect(smartCompatibility({ categories: {} } as unknown as PreviewDocument)).toBeNull();
    expect(smartCompatibility(preview({}, { unavailable: "Not offered by this source." }))).toBeNull();
  });

  it("describes sorting and limits, and which rows a choice changes", () => {
    expect(sortSummary(ROW)).toBe("Sorted by play count, descending; at most 50 tracks");
    expect(sortSummary({ sort: "random", sort_direction: "desc", limit_tracks: null })).toBe("Sorted by random order");
    expect(sortSummary({ sort: undefined })).toBeNull();
    expect(choosable(ROW)).toBe(true);
    expect(choosable({ ...ROW, untranslated: [] })).toBe(false);
    expect(choosable({ ...ROW, outcome: "skip" })).toBe(false);
  });

  it("saves a per-playlist choice in the smart playlists options, keeping the others", () => {
    const base = plan({ categories: { smart_playlists: { enabled: true, options: { untranslatable: "keep", per_playlist: { other: "snapshot" } } }, playlists: { enabled: true, options: {} } } });
    const change = perPlaylistChange(base, ROW.source_id, "exclude");
    expect(change.categories?.smart_playlists?.options).toEqual({ untranslatable: "keep", per_playlist: { other: "snapshot", [ROW.source_id]: "exclude" } });
    expect(change.categories?.playlists).toEqual({ enabled: true, options: {} });
    const cleared = perPlaylistChange(base, "other", null);
    expect(cleared.categories?.smart_playlists?.options).toEqual({ untranslatable: "keep", per_playlist: {} });
  });
});

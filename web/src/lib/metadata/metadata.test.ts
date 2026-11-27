import { describe, expect, it } from "vitest";
import type { Genre } from "@/lib/api/types";
import {
  albumEditBody,
  albumFormFromMetadata,
  bulkEditBody,
  emptyBulkForm,
  locksFromFields,
  trackEditBody,
  trackFormFromMetadata,
  validateAlbumForm,
  validateBulkForm,
  validateTrackForm,
  type TrackFormState,
} from "./edit";
import { eraCounts, eraRange, eraTitle, sortEras } from "./eras";
import { buildGenreTree, descendantIds, flattenTree, genrePath, matchesGenre, needsReview, parentChoices, withTracks } from "./genre-tree";
import { isValidPrecedence, moveItem } from "./precedence";
import { formatChangeValue, lockChange, sourceBadge, undoBlockedReason } from "./sources";

const genre = (id: string, name: string, parent_id: string | null = null, track_count = 0, extra: Partial<Genre> = {}): Genre => ({
  id,
  name,
  slug: name.toLowerCase(),
  parent_id,
  is_system: true,
  auto_created: false,
  needs_review: false,
  description: null,
  track_count,
  aliases: [],
  ...extra,
});

const GENRES = [
  genre("rock", "Rock", null, 0),
  genre("indie", "Indie rock", "rock", 3),
  genre("alt", "Alternative rock", "rock", 0),
  genre("shoegaze", "Shoegaze", "indie", 2),
  genre("jazz", "Jazz", null, 1),
  genre("pop", "pop", null, 0),
];

describe("genre tree", () => {
  it("nests, sorts and sums counts", () => {
    const tree = buildGenreTree(GENRES);
    expect(tree.map((n) => n.name)).toEqual(["Jazz", "pop", "Rock"]);
    const rock = tree.find((n) => n.id === "rock")!;
    expect(rock.children.map((n) => n.name)).toEqual(["Alternative rock", "Indie rock"]);
    expect(rock.subtreeCount).toBe(5);
    expect(flattenTree(tree).map((n) => [n.id, n.depth])).toEqual([
      ["jazz", 1],
      ["pop", 1],
      ["rock", 1],
      ["alt", 2],
      ["indie", 2],
      ["shoegaze", 3],
    ]);
  });

  it("keeps orphans and cycles visible as roots", () => {
    const tree = buildGenreTree([genre("a", "A", "b"), genre("b", "B", "a"), genre("c", "C", "missing")]);
    expect(flattenTree(tree).map((n) => n.id).sort()).toEqual(["a", "b", "c"]);
  });

  it("hides empty branches for browsing", () => {
    expect(flattenTree(withTracks(buildGenreTree(GENRES))).map((n) => n.id)).toEqual(["jazz", "rock", "indie", "shoegaze"]);
  });

  it("finds descendants, paths and valid parents", () => {
    expect([...descendantIds(GENRES, "rock")].sort()).toEqual(["alt", "indie", "rock", "shoegaze"]);
    expect(genrePath(GENRES, "shoegaze").map((g) => g.name)).toEqual(["Rock", "Indie rock", "Shoegaze"]);
    expect(parentChoices(GENRES, "indie").map((c) => c.id)).toEqual(["jazz", "pop", "rock", "alt"]);
  });

  it("matches names and normalized aliases", () => {
    const hiphop = genre("hh", "Hip-hop", null, 0, { aliases: ["hiphoprap"] });
    expect(matchesGenre(hiphop, "hip hop")).toBe(true);
    expect(matchesGenre(hiphop, "Hip-Hop/Rap")).toBe(true);
    expect(matchesGenre(hiphop, "jazz")).toBe(false);
    expect(needsReview({ auto_created: true, needs_review: true })).toBe(true);
    expect(needsReview({ auto_created: false, needs_review: true })).toBe(false);
  });
});

describe("eras", () => {
  const eras = [
    { id: "unknown", label: "Unknown", start_year: null, end_year: null, track_count: 2, album_count: 0 },
    { id: "1990s", label: "1990s", start_year: 1990, end_year: 1999, track_count: 1, album_count: 1 },
    { id: "before-1950", label: "Before 1950", start_year: null, end_year: 1949, track_count: 3, album_count: 2 },
  ];
  it("labels ranges and counts", () => {
    expect(eraRange(eras[1])).toBe("1990–1999");
    expect(eraRange(eras[2])).toBe("Before 1950");
    expect(eraRange(eras[0])).toBe("No release year in the tags");
    expect(eraTitle({ id: "unknown", label: "" })).toBe("Unknown year");
    expect(eraCounts(eras[1])).toBe("1 track · 1 album");
    expect(eraCounts(eras[2])).toBe("3 tracks · 2 albums");
  });
  it("orders before-1950, decades, unknown", () => {
    expect(sortEras(eras).map((e) => e.id)).toEqual(["before-1950", "1990s", "unknown"]);
  });
});

describe("precedence", () => {
  it("moves items within bounds", () => {
    const order = ["authoritative", "embedded", "enrichment", "inferred"];
    expect(moveItem(order, 1, -1)).toEqual(["embedded", "authoritative", "enrichment", "inferred"]);
    expect(moveItem(order, 3, 1)).toEqual(order);
    expect(moveItem(order, 0, -1)).toEqual(order);
    expect(isValidPrecedence(order)).toBe(true);
    expect(isValidPrecedence(["embedded", "embedded", "enrichment", "inferred"])).toBe(false);
  });
});

const META = {
  fields: {
    title: { value: "Opening", source: "embedded", locked: false },
    artists: { value: ["Nova Lines"], source: "embedded", locked: false },
    featured_artists: { value: [], source: null, locked: false },
    album: { value: "Night Signals", source: "embedded", locked: false },
    album_artist: { value: "Nova Lines", source: "embedded", locked: false },
    track_number: { value: 1, source: "embedded", locked: false },
    disc_number: { value: null, source: null, locked: false },
    year: { value: 2021, source: "embedded", locked: true },
    explicit: { value: null, source: null, locked: false },
    isrc: { value: null, source: null, locked: false },
    composer: { value: null, source: null, locked: false },
    genres: { value: [{ id: "g1", name: "Synthwave" }], source: "embedded", locked: false },
  },
};

describe("track edit diffing", () => {
  const initial = trackFormFromMetadata(META);
  const locks = locksFromFields(META.fields);

  it("reads the form from metadata", () => {
    expect(initial).toMatchObject({ title: "Opening", artists: ["Nova Lines"], track_number: "1", explicit: "unknown", genre_ids: ["g1"] });
    expect(locks).toMatchObject({ year: true, album: false, genres: false });
  });

  it("sends nothing when nothing changed", () => {
    expect(trackEditBody(initial, { ...initial, title: " Opening " }, locks, locks)).toEqual({});
  });

  it("sends only changed fields, clearing empties to null", () => {
    const current: TrackFormState = { ...initial, title: "Opening (Intro)", disc_number: "2", composer: "  ", explicit: "no", genre_ids: ["g2", "g1"] };
    expect(trackEditBody(initial, current, locks, locks)).toEqual({ title: "Opening (Intro)", disc_number: 2, explicit: false, genre_ids: ["g1", "g2"] });
    expect(trackEditBody(initial, { ...initial, track_number: "" }, locks, locks)).toEqual({ track_number: null });
  });

  it("sends album and album artist together, and clears both when the album is removed", () => {
    expect(trackEditBody(initial, { ...initial, album_artist: "Various" }, locks, locks)).toEqual({ album: "Night Signals", album_artist: "Various" });
    expect(trackEditBody(initial, { ...initial, album: "" }, locks, locks)).toEqual({ album: null, album_artist: null });
  });

  it("sends lock toggles only for fields that weren't edited", () => {
    const toggled = { ...locks, title: true, year: false, genres: true };
    expect(trackEditBody(initial, initial, locks, toggled)).toEqual({ lock: ["title", "genres"], unlock: ["year"] });
    // Editing the year locks it anyway, so the unlock is dropped.
    expect(trackEditBody(initial, { ...initial, year: "2020" }, locks, toggled)).toEqual({ year: 2020, lock: ["title", "genres"] });
  });

  it("validates fields", () => {
    expect(validateTrackForm({ ...initial, title: " ", artists: [""], year: "21", isrc: "bad", track_number: "0" })).toEqual({
      title: expect.any(String),
      artists: expect.any(String),
      year: expect.any(String),
      isrc: expect.any(String),
      track_number: expect.any(String),
    });
    expect(validateTrackForm({ ...initial, isrc: "us-rc1-76-07839" })).toEqual({});
  });
});

describe("bulk edit", () => {
  it("sends only applied fields and drops locks on set fields", () => {
    const state = emptyBulkForm();
    state.apply.year = true;
    state.year = "1999";
    state.apply.genres = true;
    state.genreMode = "add_remove";
    state.add_genre_ids = ["g1"];
    state.locks.year = "unlock";
    state.locks.composer = "lock";
    expect(bulkEditBody(["t1", "t2"], state)).toEqual({ track_ids: ["t1", "t2"], year: 1999, add_genre_ids: ["g1"], lock: ["composer"] });
  });

  it("validates the selection and genre modes", () => {
    const state = emptyBulkForm();
    state.apply.genres = true;
    state.genreMode = "add_remove";
    expect(validateBulkForm(state, 1001)).toMatchObject({ form: expect.stringMatching(/1,000/), genres: expect.any(String) });
  });
});

describe("album edit", () => {
  const meta = {
    fields: {
      title: { value: "Field Notes", locked: false },
      album_artist: { value: "Kestrel", locked: false },
      release_year: { value: 2018, locked: false },
      release_date: { value: null, locked: false },
      original_year: { value: null, locked: false },
      label: { value: null, locked: false },
      album_type: { value: "album", locked: false },
      compilation: { value: false, locked: false },
      artwork: { value: null, locked: false },
    },
  };
  it("diffs and validates", () => {
    const initial = albumFormFromMetadata(meta);
    const locks = locksFromFields(meta.fields);
    expect(albumEditBody(initial, { ...initial, title: "Field Notes (Deluxe)", album_type: "ep" }, locks, { ...locks, label: true })).toEqual({
      title: "Field Notes (Deluxe)",
      album_type: "ep",
      lock: ["label"],
    });
    expect(validateAlbumForm({ ...initial, release_date: "2018-13-45" })).toHaveProperty("release_date");
  });
});

describe("sources and history", () => {
  it("maps sources to badges", () => {
    expect(sourceBadge({ source: "user" })).toEqual({ label: "Edited", tone: "edited" });
    expect(sourceBadge({ source: "embedded" })).toEqual({ label: "From tags", tone: "tags" });
    expect(sourceBadge({ source: "filename" })).toEqual({ label: "From filename", tone: "inferred" });
    expect(sourceBadge({ source: null })).toBeNull();
  });

  it("formats history values and lock changes", () => {
    expect(formatChangeValue("artists", { ids: ["a"], names: ["Nova Lines", "Ava"] })).toBe("Nova Lines, Ava");
    expect(formatChangeValue("album", { id: "x", title: "Night Signals", album_artist: "Nova Lines" })).toBe("Night Signals (Nova Lines)");
    expect(formatChangeValue("genres", [{ id: "g", name: "Jazz" }])).toBe("Jazz");
    expect(formatChangeValue("genres", ["g1", "gone"], (id) => (id === "g1" ? "Jazz" : undefined))).toBe("Jazz, a removed genre");
    expect(formatChangeValue("year", null)).toBe("—");
    expect(formatChangeValue("explicit", true)).toBe("Explicit");
    expect(lockChange({ old_locked: false, new_locked: true })).toBe("Locked");
    expect(lockChange({ old_locked: true, new_locked: true })).toBeNull();
  });

  it("explains why a change can't be undone", () => {
    expect(undoBlockedReason({ action: "merge", undoable: false, undone_at: null })).toMatch(/Merges/);
    expect(undoBlockedReason({ action: "edit", undoable: true, undone_at: "2026-01-01" })).toBe("Already undone");
    expect(undoBlockedReason({ action: "edit", undoable: true, undone_at: null })).toBeNull();
  });
});

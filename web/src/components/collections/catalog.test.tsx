import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AlbumCompleteness, AlbumList, Discography, DiscographyRelease, EditionComparison } from "@/lib/collections/catalog";
import { AlbumCompletenessPanel, EditionComparisonTable } from "./album-completeness";
import { AlbumCompletenessList } from "./album-list";
import { ArtistDiscography, discographyParams } from "./discography";

let permissions = ["collections.use", "library.view"];
const discography = vi.fn();
const albumCompleteness = vi.fn();
const refreshAlbum = vi.fn();
const albumList = vi.fn();
const checkAlbums = vi.fn();
const matches = vi.fn();
const confirmMatch = vi.fn();

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => "/collections/albums" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/collections/catalog", async (original) => {
  const actual = await original<typeof import("@/lib/collections/catalog")>();
  return {
    ...actual,
    catalogApi: {
      ...actual.catalogApi,
      discography: (...a: unknown[]) => discography(...a),
      albumCompleteness: (...a: unknown[]) => albumCompleteness(...a),
      refreshAlbum: (...a: unknown[]) => refreshAlbum(...a),
      albumList: (...a: unknown[]) => albumList(...a),
      checkAlbums: () => checkAlbums(),
      matches: (...a: unknown[]) => matches(...a),
      confirmMatch: (...a: unknown[]) => confirmMatch(...a),
    },
  };
});

const ARTIST = "0193a2b4-0000-7000-8000-0000000000a1";
const ALBUM = "0193a2b4-0000-7000-8000-0000000000b1";

function release(over: Partial<DiscographyRelease> = {}): DiscographyRelease {
  return {
    release_group_id: "g1",
    edition_id: "e1",
    album_id: null,
    title: "Catalog only",
    artwork_url: null,
    release_date: "2001-05-01",
    year: 2001,
    category: "studio",
    primary_type: "album",
    secondary_types: [],
    edition: null,
    editions: 1,
    owned_editions: 0,
    expected: 10,
    owned: null,
    missing: null,
    completion: null,
    provisional: false,
    monitored: false,
    monitored_release: false,
    external: true,
    availability: null,
    quality: null,
    upcoming: false,
    ...over,
  };
}

function page(items: DiscographyRelease[], next: string | null = null): Discography {
  return { artist: { id: ARTIST, name: "Band", musicbrainz_id: null }, items, next_cursor: next, refreshed_at: "2026-12-01T10:00:00Z", provisional: false, catalog_known: true, categories: { studio: 2, single: 1 }, total: items.length };
}

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  permissions = ["collections.use", "library.view"];
  vi.clearAllMocks();
});

describe("Discography", () => {
  it("turns filters into the documented query", () => {
    expect(discographyParams({ type: "single", ownership: "missing", completion: "all", monitoring: "yes", year: "1997" })).toEqual({
      release_type: "single",
      ownership: "missing",
      completion: undefined,
      monitored: true,
      year: 1997,
      limit: 50,
    });
    expect(discographyParams({ type: "all", ownership: "all", completion: "incomplete", monitoring: "no", year: "12" }).year).toBeUndefined();
  });

  it("shows owned and catalog releases apart, grouped by category, and loads more", async () => {
    discography.mockResolvedValueOnce(
      page(
        [
          release({ title: "Owned album", album_id: ALBUM, external: false, owned: 10, missing: 0, completion: 100, owned_editions: 1 }),
          release({ title: "Half", album_id: "a2", external: false, owned: 5, missing: 5, completion: 50 }),
          release(),
          release({ title: "A single", category: "single", expected: 2, monitored: true }),
        ],
        "next",
      ),
    );
    discography.mockResolvedValueOnce(page([release({ title: "Later", release_date: "2020" })]));
    wrap(<ArtistDiscography artistId={ARTIST} />);
    const rows = await screen.findAllByTestId("discography-release");
    expect(rows.map((r) => r.getAttribute("data-ownership"))).toEqual(["owned", "partial", "catalog", "catalog"]);
    expect(screen.getByRole("list", { name: "Studio albums" })).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "Singles" })).toBeInTheDocument();
    expect(within(rows[0]).getByRole("link", { name: "Owned album" })).toHaveAttribute("href", `/albums/${ALBUM}`);
    expect(within(rows[0]).getByText("In your library")).toBeInTheDocument();
    expect(within(rows[1]).getByText("5 of 10 tracks")).toBeInTheDocument();
    expect(within(rows[1]).getByText(/5 missing · 50 %/)).toBeInTheDocument();
    expect(within(rows[2]).getByText("Not in your library")).toBeInTheDocument();
    expect(within(rows[3]).getByText("Monitored")).toBeInTheDocument();
    expect(discography).toHaveBeenCalledWith(ARTIST, expect.objectContaining({ limit: 50, cursor: null }));
    await userEvent.click(screen.getByTestId("discography-more"));
    expect(await screen.findByText("Later")).toBeInTheDocument();
    expect(discography).toHaveBeenLastCalledWith(ARTIST, expect.objectContaining({ cursor: "next" }));
  });

  it("says when the catalog hasn't been fetched", async () => {
    discography.mockResolvedValue({ ...page([release({ title: "Mine", external: false, album_id: ALBUM, owned: 3, expected: null })]), catalog_known: false });
    wrap(<ArtistDiscography artistId={ARTIST} />);
    expect(await screen.findByText("3 owned")).toBeInTheDocument();
    expect(screen.getByTestId("discography-source")).toHaveTextContent("hasn’t fetched this artist’s releases");
  });
});

function completeness(over: Partial<AlbumCompleteness> = {}): AlbumCompleteness {
  const tracks = Array.from({ length: 15 }, (_, i) => ({
    disc_number: 1,
    position: i + 1,
    title: `Song ${i + 1}`,
    length_ms: 200_000,
    is_bonus: false,
    identity_key: `isrc:X${i}`,
    edition_track_id: null,
    isrc: null,
    musicbrainz_recording_id: null,
    satisfaction: i === 12 || i === 13 ? ("missing" as const) : ("owned" as const),
    track_id: i === 12 || i === 13 ? null : `t${i}`,
    track: null,
    playable: true,
    match: null,
    candidate_track_id: null,
    issues: [],
  }));
  return {
    album_id: ALBUM,
    title: "Fifteen",
    edition: null,
    expected: 15,
    owned: 13,
    missing: 2,
    unverified: 0,
    playable: 13,
    quality_fail: 0,
    completion: 86.67,
    provisional: false,
    computed: true,
    catalog_state: "complete",
    issues: [{ kind: "missing_track", count: 2, items: [] }, { kind: "duplicate", count: 1, items: [] }],
    tracks,
    extra_tracks: [],
    can_fetch: true,
    computed_at: null,
    ...over,
  };
}

describe("Album completeness", () => {
  it("shows the counts and exactly which tracks are missing", async () => {
    albumCompleteness.mockResolvedValue(completeness());
    wrap(<AlbumCompletenessPanel albumId={ALBUM} />);
    expect(await screen.findByTestId("album-completeness-summary")).toHaveTextContent("13 of 15 tracks · 2 missing · 86.67 %");
    await userEvent.click(screen.getByRole("button", { name: "Show which tracks are missing" }));
    const missing = within(screen.getByTestId("album-missing")).getAllByRole("listitem");
    expect(missing.map((m) => m.textContent)).toEqual(["13Song 133:20", "14Song 143:20"]);
    expect(screen.getByTestId("album-issues")).toHaveTextContent("Duplicate track entries: 1");
  });

  it("labels provisional expectations and checks the tracklist on request", async () => {
    albumCompleteness.mockResolvedValue(completeness({ provisional: true, catalog_state: "provisional", completion: 86.67 }));
    refreshAlbum.mockResolvedValue({ job: { id: "j1", state: "queued" } });
    wrap(<AlbumCompletenessPanel albumId={ALBUM} />);
    expect(await screen.findByTestId("album-completeness-summary")).toHaveTextContent("86.67 % (provisional)");
    expect(screen.getByText(/Provisional: compared with the track count/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Check the tracklist" }));
    await waitFor(() => expect(refreshAlbum).toHaveBeenCalledWith(ALBUM));
  });

  it("hides the tracklist check from people who can't use collections", async () => {
    permissions = ["library.view"];
    albumCompleteness.mockResolvedValue(completeness({ expected: null, completion: null, owned: 4, missing: null, provisional: true, tracks: [], issues: [] }));
    wrap(<AlbumCompletenessPanel albumId={ALBUM} />);
    expect(await screen.findByTestId("album-completeness-summary")).toHaveTextContent("4 owned");
    expect(screen.queryByRole("button", { name: "Check the tracklist" })).not.toBeInTheDocument();
    expect(screen.getByText(/doesn’t know this album’s tracklist yet/)).toBeInTheDocument();
  });

  it("compares editions in a table", () => {
    const comparison: EditionComparison = {
      editions: [
        { id: "e1", release_group_id: "g", album_id: ALBUM, title: "Album", artist_name: "Band", edition_label: null, edition_kinds: [], status: "official", country: "GB", release_date: "2001", barcode: null, disc_count: 1, track_count: 1, artwork_url: null, musicbrainz_release_id: null, catalog_state: "complete", refreshed_at: null, providers: [], stats: null, extra_discs: 0, different_order: false, exclusive: 0 },
        { id: "e2", release_group_id: "g", album_id: null, title: "Album", artist_name: "Band", edition_label: "Deluxe Edition", edition_kinds: ["deluxe"], status: "official", country: "XW", release_date: "2011", barcode: null, disc_count: 2, track_count: 2, artwork_url: null, musicbrainz_release_id: null, catalog_state: "complete", refreshed_at: null, providers: [], stats: null, extra_discs: 1, different_order: false, exclusive: 1 },
      ],
      recordings: [
        { key: "a", title: "Song", length_ms: 1, in: [{ disc_number: 1, position: 1, bonus: false, state: "owned" }, { disc_number: 1, position: 1, bonus: false, state: "owned" }], owned: true, track_id: "t", shared: true, exclusive_to: null, bonus: false, alternate_mastering: false, missing: false },
        { key: "b", title: "Bonus", length_ms: 1, in: [null, { disc_number: 2, position: 1, bonus: true, state: "missing" }], owned: false, track_id: null, shared: false, exclusive_to: "e2", bonus: true, alternate_mastering: false, missing: true },
      ],
      summary: { shared: 1, exclusive: 1, bonus: 1, alternate_masterings: 0, owned: 1, missing: 1 },
    };
    render(<EditionComparisonTable comparison={comparison} />);
    expect(screen.getByTestId("edition-summary")).toHaveTextContent("1 shared · 1 exclusive · 1 bonus · 1 owned · 1 missing");
    expect(screen.getByRole("columnheader", { name: /Deluxe Edition/ })).toHaveTextContent("+1 disc");
    const bonus = screen.getByRole("row", { name: /Bonus/ });
    expect(within(bonus).getByText("Not on it")).toBeInTheDocument();
    expect(within(bonus).getByText("2-1 · Missing")).toBeInTheDocument();
  });
});

describe("Albums list", () => {
  function list(over: Partial<AlbumList> = {}): AlbumList {
    return {
      items: [{ album_id: ALBUM, title: "Fifteen", artist: { id: ARTIST, name: "Band" }, artwork_url: null, year: 2001, edition_id: "e1", edition_label: null, catalog_state: "complete", expected: 15, owned: 13, missing: 2, completion: 86.67, provisional: false, computed_at: null }],
      next_cursor: null,
      pending: 0,
      restricted: false,
      totals: { complete: 3, incomplete: 1, unknown: 0 },
      ...over,
    };
  }

  it("lists incomplete albums with their counts", async () => {
    albumList.mockResolvedValue(list());
    wrap(<AlbumCompletenessList />);
    const row = await screen.findByTestId("album-completeness-row");
    expect(within(row).getByRole("link", { name: "Fifteen" })).toHaveAttribute("href", `/albums/${ALBUM}`);
    expect(row).toHaveTextContent("13 of 15 tracks");
    expect(row).toHaveTextContent("86.67 %");
    expect(albumList).toHaveBeenCalledWith(expect.objectContaining({ state: "incomplete", sort: "completion" }));
    expect(screen.queryByTestId("match-review")).not.toBeInTheDocument(); // reviewers only
  });

  it("offers to check albums nobody evaluated yet", async () => {
    albumList.mockResolvedValue(list({ items: [], pending: 120 }));
    checkAlbums.mockResolvedValue({ job: { id: "j1", state: "queued" } });
    wrap(<AlbumCompletenessList />);
    expect(await screen.findByTestId("albums-pending")).toHaveTextContent("120 albums not checked yet.");
    await userEvent.click(screen.getByRole("button", { name: "Check all albums" }));
    await waitFor(() => expect(checkAlbums).toHaveBeenCalled());
  });

  it("shows matches to review to people who review metadata", async () => {
    permissions = ["collections.use", "library.view", "metadata.edit"];
    albumList.mockResolvedValue(list());
    matches.mockResolvedValue({
      items: [{ id: "m1", identity_key: "isrc:X", state: "review", confidence: 0.96, method: "score", evidence: {}, origin: "auto", reviewed_at: null, expected: { title: "Opening", artist: "Band", release: "Words", edition_id: null, disc_number: 1, position: 1, length_ms: null, isrc: null }, track: { id: "t", title: "Opening (2009)", artists: ["Band"], album_id: null, album: "Words", disc_number: 1, track_number: 1, duration_ms: 1, available: true }, updated_at: "2026-12-04T10:00:00Z" }],
      next_cursor: null,
    });
    confirmMatch.mockResolvedValue({ id: "m1", state: "verified" });
    wrap(<AlbumCompletenessList />);
    const item = await screen.findByTestId("match-review-item");
    expect(item).toHaveTextContent("Expected: Opening by Band on Words");
    expect(item).toHaveTextContent("Confidence 96 %");
    await userEvent.click(within(item).getByRole("button", { name: /^Confirm/ }));
    await waitFor(() => expect(confirmMatch).toHaveBeenCalledWith("m1"));
  });
});

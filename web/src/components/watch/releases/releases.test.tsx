import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Releases } from "@/components/watch/artist/releases";
import { Lifecycle } from "@/components/watch/release/lifecycle";
import type { ReleaseDetail } from "@/lib/watch/release";
import type { ReleaseSummary } from "@/lib/watch/types";
import { ReleaseList } from "./release-list";

const list = vi.fn();
const forAlbum = vi.fn();
const detail = vi.fn();

vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["watch.use", "library.view"] }) }));
vi.mock("@/lib/watch/release", async (original) => {
  const actual = await original<typeof import("@/lib/watch/release")>();
  return {
    ...actual,
    watchReleaseApi: {
      ...actual.watchReleaseApi,
      list: (...a: unknown[]) => list(...a),
      forAlbum: (...a: unknown[]) => forAlbum(...a),
      detail: (...a: unknown[]) => detail(...a),
    },
  };
});

const GROUP = "0193a2b4-0000-7000-8000-0000000000c1";
const ALBUM = "0193a2b4-0000-7000-8000-0000000000b1";
const ARTIST = "0193a2b4-0000-7000-8000-0000000000a1";

function summary(over: Partial<ReleaseSummary> = {}): ReleaseSummary {
  return {
    release_group_id: GROUP,
    title: "Aurora",
    artist_name: "The Band",
    artist_id: ARTIST,
    musicbrainz_artist_id: null,
    musicbrainz_release_group_id: null,
    primary_type: "album",
    secondary_types: [],
    date: "2027-06-02",
    date_precision: "day",
    date_confidence: "conflicting",
    release_timezone: null,
    lifecycle: "delayed",
    lifecycle_changed_at: null,
    announced_at: null,
    released_at: null,
    checked_at: null,
    genres: [],
    album_id: ALBUM,
    artwork_url: null,
    followed: true,
    monitored: true,
    owned: false,
    ...over,
  };
}

function release(over: Partial<ReleaseDetail> = {}): ReleaseDetail {
  return {
    summary: summary(),
    editions: [],
    sources: [
      { provider: "musicbrainz", kind: "release_group", external_id: "mb", state: "ok", edition_id: null, checked_at: null, date: "2027-06-02" },
      { provider: "deezer", kind: "release", external_id: "1", state: "ok", edition_id: null, checked_at: null, date: "2027-07" },
      { provider: "deezer", kind: "release", external_id: "2", state: "ok", edition_id: null, checked_at: null, date: "2027-07" },
    ],
    date_history: [{ observed_at: "2027-03-01T10:00:00Z", provider: "musicbrainz", edition_id: null, old_value: "2027-05-22", new_value: "2027-06-02", old_precision: "day", new_precision: "day", confidence: "catalog" }],
    changes: [],
    tracks: [
      { position: 1, disc: 1, title: "First Light", recording_mbid: null, available_since: "2027-03-01", owned_track_id: null, missing_recording_id: null, state: "released" },
      { position: 2, disc: 1, title: "Dusk", recording_mbid: null, available_since: null, owned_track_id: null, missing_recording_id: null, state: "upcoming" },
    ],
    completion: { owned: 0, released: 1, total: 2, partial: true, edition_id: "e1" },
    collection_id: null,
    acquisition: null,
    quality: null,
    storage: null,
    regions: [{ region: "GB", state: "scheduled", available_from: "2027-06-02", providers: ["musicbrainz"], edition_ids: [], preferred: true }],
    ...over,
  };
}

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  list.mockReset();
  forAlbum.mockReset();
  detail.mockReset();
});

describe("release status on the album page", () => {
  it("finds the release by album and shows its lifecycle, date, sources, tracks and regions", async () => {
    forAlbum.mockResolvedValue({ items: [summary()], next_cursor: null });
    detail.mockResolvedValue(release());
    const { Component } = Lifecycle;
    wrap(<Component albumId={ALBUM} title="Aurora" surface="album" />);
    const panel = await screen.findByTestId("release-lifecycle");
    expect(forAlbum).toHaveBeenCalledWith(ALBUM);
    expect(detail).toHaveBeenCalledWith(GROUP);
    expect(Lifecycle.available).toBe(true);
    expect(within(panel).getByText("Delayed")).toBeInTheDocument();
    expect(within(panel).getByTestId("release-lifecycle-date")).toHaveTextContent("Expected 2 June 2027");
    expect(within(panel).getByText("Sources disagree")).toBeInTheDocument();
    expect(within(panel).getByTestId("release-lifecycle-completion")).toHaveTextContent("1 of 2 tracks out · 0 owned · 1 track is out ahead of the release");
    expect(within(panel).getByRole("link", { name: "Release page" })).toHaveAttribute("href", `/watch/releases/${GROUP}`);
    // the tracks of a partial release: one out since its single, one not yet
    const tracks = within(panel).getByTestId("release-lifecycle-tracks");
    expect(within(tracks).getByText("Out since 1 March 2027")).toBeInTheDocument();
    expect(within(tracks).getByText("Not out yet")).toBeInTheDocument();
    // one row per source, Deezer's own date beside MusicBrainz's
    const sources = within(panel).getByTestId("release-lifecycle-sources");
    expect(within(sources).getAllByRole("listitem")).toHaveLength(2);
    expect(within(sources).getByText("July 2027")).toBeInTheDocument();
    expect(within(panel).getByTestId("release-lifecycle-regions")).toHaveTextContent("United Kingdom · your region");
    expect(within(panel).getByTestId("release-lifecycle-history")).toHaveTextContent("22 May 2027 → 2 June 2027 (MusicBrainz)");
    expect(panel.innerHTML).not.toMatch(/https?:/);
  });

  it("says so when the album isn't linked to a catalog release, and regions stay unknown without a source", async () => {
    forAlbum.mockResolvedValue({ items: [], next_cursor: null });
    const { Component } = Lifecycle;
    const { unmount } = wrap(<Component albumId={ALBUM} title="Aurora" surface="album" />);
    expect(await screen.findByTestId("release-lifecycle-unlinked")).toBeInTheDocument();
    expect(detail).not.toHaveBeenCalled();
    unmount();
    detail.mockResolvedValue(release({ regions: null, summary: summary({ date: "2027-06", date_precision: "month", date_confidence: "catalog", lifecycle: "announced" }) }));
    wrap(<Component releaseGroupId={GROUP} title="Aurora" surface="release" />);
    const panel = await screen.findByTestId("release-lifecycle");
    expect(forAlbum).toHaveBeenCalledTimes(1);
    expect(within(panel).getByTestId("release-lifecycle-date")).toHaveTextContent("Expected June 2027");
    expect(within(panel).getByText("Month only")).toBeInTheDocument();
    expect(within(panel).queryByText("From the catalog")).not.toBeInTheDocument();
    expect(within(panel).getByText(/Regional availability: unknown/)).toBeInTheDocument();
    expect(within(panel).queryByRole("link", { name: "Release page" })).not.toBeInTheDocument();
  });
});

describe("release lists", () => {
  it("list the releases a page fixes (monitored ones here) and filter them", async () => {
    list.mockResolvedValue({ items: [summary(), summary({ release_group_id: "g2", title: "Older", date: "2019", date_precision: "year", date_confidence: "catalog", lifecycle: "available" })], next_cursor: null });
    const user = userEvent.setup();
    wrap(<ReleaseList fixed={{ monitored: true }} label="Monitored releases" empty={{ title: "No monitored releases yet", description: "Monitor an artist or a release." }} />);
    const rows = await screen.findAllByTestId("watch-release-row");
    expect(rows).toHaveLength(2);
    expect(list.mock.calls[0][0]).toMatchObject({ monitored: true, sort: "-date", limit: 50 });
    expect(within(rows[0]).getByRole("link", { name: "Aurora" })).toHaveAttribute("href", `/watch/releases/${GROUP}`);
    expect(within(rows[1]).getByTestId("watch-release-date")).toHaveTextContent("Released 2019");
    // the page fixes "monitored": no "Yours" filter
    expect(screen.queryByRole("combobox", { name: "Yours" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("combobox", { name: "Status" }));
    await user.click(await screen.findByRole("option", { name: "Upcoming" }));
    await waitFor(() => expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ upcoming: true, monitored: true }), expect.anything()));
  });

  it("show one artist's releases without repeating the artist", async () => {
    list.mockResolvedValue({ items: [], next_cursor: null });
    const { Component } = Releases;
    wrap(<Component artistId={ARTIST} name="The Band" />);
    expect(await screen.findByText("No releases in the catalog yet")).toBeInTheDocument();
    expect(Releases.available).toBe(true);
    expect(list.mock.calls[0][0]).toMatchObject({ artist_id: ARTIST, limit: 10 });
    expect(screen.queryByRole("textbox", { name: "Search releases" })).not.toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Type" })).toBeInTheDocument();
  });
});

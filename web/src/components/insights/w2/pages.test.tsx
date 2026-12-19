/**
 * The pages about what is played, taste, discovery and achievements, drawn from answers the server gave
 * (`lib/insights/w2/answers.json`: made-up listeners, shortened lists): every page in each of its states, what can be opened,
 * played and changed on it, what its address says, and axe.
 */
import { act, cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { insightsPreferences, insightsStatus, insightsVocabulary, methodology } from "@/lib/insights/fixtures";
import type { DatasetInfo } from "@/lib/insights/types";
import RECORDED from "@/lib/insights/w2/answers.json";
import type { Achievements, AlbumPage as AlbumData, ArtistPage as ArtistData, ArtistsCompared, Discovery, Ranking, Recommendations, TasteDiversity, TasteEvolution, TasteProfile, TasteSound, TasteVersions, TrackPage as TrackData, UnfinishedAlbums as Unfinished, UnplayedFavorites as Unplayed } from "@/lib/insights/w2/types";
import { expectAccessible, refusal, renderWithQueries } from "@/lib/insights/w4/testing";
import { AchievementsPage } from "../achievements/achievements-page";
import { DiscoveryPage } from "../discovery/discovery-page";
import { RecommendationsPage } from "../discovery/recommendations-page";
import { MethodologyProvider } from "../methodology";
import { AlbumPage } from "../one/album-page";
import { ArtistPage } from "../one/artist-page";
import { ArtistsCompare } from "../one/artists-compare";
import { TrackPage } from "../one/track-page";
import { UnfinishedAlbums } from "../one/unfinished-albums";
import { UnplayedFavorites } from "../one/unplayed-favorites";
import { RankingsPage } from "../rankings/rankings-page";
import { TasteChangesPage } from "../taste/changes-page";
import { TasteDiversityPage } from "../taste/diversity-page";
import { TasteProfilePage } from "../taste/profile-page";
import { TasteSoundPage } from "../taste/sound-page";
import { TasteVersionsPage } from "../taste/versions-page";
import { SoundtrackMenu } from "./soundtrack-menu";
import { YourListeningLink } from "./your-listening-link";

const ALMA = RECORDED.artist.artist.id;
const TESS = RECORDED.compared.items[1].artist.id;
const ALBUM = RECORDED.album.album.id;
const MORNING = RECORDED.track.track.track_id;
const ALL = ["library.stream", "library.view", "playlists.create", "collections.use", "acquisition.request"];
let permissions: string[] = ALL;
let address = "";
/** Whether the workspace has Insights on. */
let on = true;
const { insights, played, taste, achievements, router, tracks, discovery, toast, playTracks, mixes } = vi.hoisted(() => ({
  insights: { status: vi.fn(), vocabulary: vi.fn(), methodology: vi.fn(), query: vi.fn(), items: vi.fn(), values: vi.fn(), preferences: vi.fn(), savePreferences: vi.fn() },
  played: { ranking: vi.fn(), artist: vi.fn(), artists: vi.fn(), album: vi.fn(), track: vi.fn(), unfinished: vi.fn(), unplayed: vi.fn() },
  taste: { profile: vi.fn(), reset: vi.fn(), undoReset: vi.fn(), evolution: vi.fn(), diversity: vi.fn(), sound: vi.fn(), versions: vi.fn(), timeMachine: vi.fn(), discovery: vi.fn(), recommendations: vi.fn() },
  achievements: { list: vi.fn(), seen: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
  tracks: { byIds: vi.fn() },
  discovery: { addWishlist: vi.fn(), acquire: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
  playTracks: vi.fn(),
  mixes: { generate: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/insights/here", useSearchParams: () => new URLSearchParams(address) }));
vi.mock("@/lib/workspace/use-workspace", () => ({ useWorkspace: () => ({ data: { insights: on } }) }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions }, preferences: null }) }));
vi.mock("@/lib/auth/use-demo", () => ({ useGuestDemo: () => null }));
vi.mock("@/lib/library/play", () => ({ playTracks }));
vi.mock("@/components/library/track-list", () => ({ TrackRow: ({ track }: { track: { title: string } }) => <div role="listitem">{track.title}</div> }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...insights } };
});
vi.mock("@/lib/insights/w2/api", async (original) => ({ ...(await original<typeof import("@/lib/insights/w2/api")>()), playedApi: played, tasteApi: taste, achievementsApi: achievements }));
vi.mock("@/lib/timemachine/mixes", async (original) => ({ ...(await original<typeof import("@/lib/timemachine/mixes")>()), mixesApi: mixes }));
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, tracksApi: { ...actual.tracksApi, ...tracks }, discoveryApi: { ...actual.discoveryApi, ...discovery } };
});

/** A recorded answer, whole and its own, so a test may change it. */
const copy = <T,>(key: keyof typeof RECORDED) => structuredClone(RECORDED[key]) as unknown as T;
const metrics = (keys: string[]) => keys.map((key) => ({ key, label: key, unit: "count", additive: true, basis: "measured" as const, definition: null, description: "" }));
const LISTENING: DatasetInfo = {
  key: "listening",
  label: "What you play",
  description: "",
  scope: "personal",
  listening: true,
  timeless: false,
  has_items: true,
  metrics: metrics(["plays", "listened_ms"]),
  dimensions: [],
  fields: [
    { key: "artist", label: "Artist", kind: "entity", entity: "artist", grain: null, ops: ["eq", "in"], unit: null, minimum: null, maximum: null, group: "", values: [] },
    { key: "device", label: "Device", kind: "choice", entity: null, grain: null, ops: ["eq", "in"], unit: null, minimum: null, maximum: null, group: "", values: [{ id: "web", label: "Website" }] },
  ],
};

beforeEach(() => {
  permissions = ALL;
  address = "";
  on = true;
  for (const group of [insights, played, taste, achievements, router, tracks, discovery, toast, mixes]) for (const fn of Object.values(group)) fn.mockReset();
  playTracks.mockReset();
  insights.status.mockResolvedValue(insightsStatus());
  insights.vocabulary.mockResolvedValue(insightsVocabulary({ datasets: ["listening", "discovery", "recommendations", "usage"].map((key) => ({ ...LISTENING, key })) }));
  insights.methodology.mockResolvedValue(methodology());
  insights.preferences.mockResolvedValue(insightsPreferences());
  insights.savePreferences.mockImplementation(async (changes: object) => insightsPreferences(changes));
  insights.items.mockResolvedValue({ items: [], total: 0, next_offset: null });
  insights.values.mockResolvedValue({ items: [], more: false });
  tracks.byIds.mockImplementation(async (ids: string[]) => ({ items: ids.map((id) => ({ id })) }));
  played.ranking.mockImplementation(async ({ kind }: { kind: string }) => copy<Ranking>(kind === "artists" ? "artists" : "tracks"));
  played.artist.mockImplementation(async () => copy<ArtistData>("artist"));
  played.artists.mockImplementation(async () => copy<ArtistsCompared>("compared"));
  played.album.mockImplementation(async () => copy<AlbumData>("album"));
  played.track.mockImplementation(async () => copy<TrackData>("track"));
  played.unfinished.mockImplementation(async () => copy<Unfinished>("unfinished"));
  played.unplayed.mockImplementation(async () => copy<Unplayed>("favorites"));
  taste.profile.mockImplementation(async () => copy<TasteProfile>("taste"));
  taste.evolution.mockImplementation(async () => copy<TasteEvolution>("evolution"));
  taste.diversity.mockImplementation(async () => copy<TasteDiversity>("diversity"));
  taste.sound.mockImplementation(async () => copy<TasteSound>("sound"));
  taste.versions.mockImplementation(async () => copy<TasteVersions>("versions"));
  taste.discovery.mockImplementation(async () => copy<Discovery>("discovery"));
  taste.recommendations.mockImplementation(async () => copy<Recommendations>("recommendations"));
  achievements.list.mockImplementation(async () => copy<Achievements>("achievements"));
  achievements.seen.mockResolvedValue({ marked: 1, unseen: 0 });
});

const show = (node: ReactNode) =>
  renderWithQueries(
    <MethodologyProvider>
      <h1>Insights</h1>
      {node}
    </MethodologyProvider>,
  );
/** The address the page last went to. */
const went = () => new URL(router.replace.mock.lastCall![0] as string, "http://x").searchParams;

interface PageCase {
  node: () => ReactNode;
  /** What is there once it's drawn. */
  ready: string;
  call: ReturnType<typeof vi.fn>;
  /** The address it has. */
  at?: string;
}
const PAGES: Record<string, PageCase> = {
  tracks: { node: () => <RankingsPage page="tracks" />, ready: "ranking", call: played.ranking },
  artists: { node: () => <RankingsPage page="artists" />, ready: "ranking", call: played.ranking },
  artist: { node: () => <ArtistPage id={ALMA} />, ready: "artist-numbers", call: played.artist },
  album: { node: () => <AlbumPage id={ALBUM} />, ready: "album-tracks", call: played.album },
  track: { node: () => <TrackPage trackKey={MORNING} />, ready: "track-numbers", call: played.track },
  compare: { node: () => <ArtistsCompare />, ready: "artists-table", call: played.artists, at: `ids=${ALMA}&ids=${TESS}` },
  unfinished: { node: () => <UnfinishedAlbums />, ready: "unfinished-albums", call: played.unfinished },
  favorites: { node: () => <UnplayedFavorites />, ready: "unplayed-favorites", call: played.unplayed },
  taste: { node: () => <TasteProfilePage />, ready: "taste-traits", call: taste.profile },
  changes: { node: () => <TasteChangesPage />, ready: "changes-music", call: taste.evolution },
  diversity: { node: () => <TasteDiversityPage />, ready: "diversity-repetition", call: taste.diversity },
  sound: { node: () => <TasteSoundPage />, ready: "sound-spread", call: taste.sound, at: "bpm_min=100&energy_level=medium" },
  versions: { node: () => <TasteVersionsPage />, ready: "versions-works", call: taste.versions },
  discovery: { node: () => <DiscoveryPage />, ready: "discovery-released", call: taste.discovery },
  recommendations: { node: () => <RecommendationsPage />, ready: "recommendations-learning", call: taste.recommendations },
  achievements: { node: () => <AchievementsPage />, ready: "achievements-families", call: achievements.list },
};
const NAMES = Object.keys(PAGES);

async function drawn(name: string) {
  const page = PAGES[name];
  address = page.at ?? "";
  const view = show(page.node());
  await screen.findByTestId(page.ready);
  return view;
}

describe("every page", () => {
  it.each(NAMES)("%s: draws what the server answers, with nothing axe objects to", async (name) => {
    const { container } = await drawn(name);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(container.textContent).not.toMatch(/undefined|NaN|\[object|\bnull\b/);
    // What the numbers say about somebody's music, and nothing else.
    expect(container.textContent).not.toMatch(/dislike|bored|personality|congratulations|awesome|great job/i);
    await expectAccessible(container);
  });

  it.each(NAMES)("%s: says that it couldn't load, and tries again", async (name) => {
    const { call, ready, at, node } = PAGES[name];
    const answer = call.getMockImplementation()!;
    call.mockRejectedValue(refusal(500, "internal_error"));
    address = at ?? "";
    show(node());
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/Couldn’t load/);
    call.mockImplementation(answer);
    await userEvent.click(within(alert).getByRole("button", { name: /try again|retry/i }));
    expect(await screen.findByTestId(ready)).toBeInTheDocument();
  });

  it.each(NAMES)("%s: keeps older numbers when newer ones don't come, and says so", async (name) => {
    const { client } = await drawn(name);
    PAGES[name].call.mockRejectedValue(refusal(503, "unavailable"));
    await act(() => client.invalidateQueries({ predicate: (q) => q.queryKey[0] === "insights" }));
    expect(await screen.findByText(/Out of date|These numbers are from/)).toBeInTheDocument();
    expect(screen.getByTestId(PAGES[name].ready)).toBeInTheDocument();
  });

  it.each(["tracks", "taste", "changes", "diversity", "sound", "versions", "discovery", "recommendations", "achievements"])("%s: says one thing to somebody who hasn't played anything", async (name) => {
    insights.status.mockResolvedValue(insightsStatus({ history: { first_day: null, last_day: null, counted_through: null, counting: false } }));
    show(PAGES[name].node());
    expect(await screen.findByText("Nothing played yet")).toBeInTheDocument();
    expect(screen.queryByTestId(PAGES[name].ready)).toBeNull();
  });
});

describe("a ranking", () => {
  it("answers first, asks for what the address says, and compares unless that is turned off", async () => {
    address = "period=year%3A2015&order=listened_ms&page=2";
    show(<RankingsPage page="tracks" />);
    await screen.findByTestId("ranking");
    expect(played.ranking.mock.lastCall![0]).toMatchObject({ kind: "tracks", order: "listened_ms", limit: 50, offset: 50, period: { spec: "year:2015" }, compare: "previous" });
    expect(screen.queryByTestId("ranking-lead")).toBeNull(); // the first place isn't on the second page
    cleanup();
    address = "compare=none";
    show(<RankingsPage page="tracks" />);
    expect(await screen.findByTestId("ranking-lead")).toHaveTextContent(/^You played .* most: /);
    expect(played.ranking.mock.lastCall![0]).toMatchObject({ order: "plays", offset: 0, compare: null });
  });

  it("goes to another order and another list through the address, from its first page", async () => {
    address = "page=3";
    show(<RankingsPage page="tracks" />);
    await screen.findByTestId("ranking");
    await userEvent.click(screen.getByRole("combobox", { name: "Order by" }));
    await userEvent.click(screen.getByRole("option", { name: "Skips" }));
    expect([...went()]).toEqual([["order", "skips"]]);
    await userEvent.click(screen.getByRole("combobox", { name: "List" }));
    await userEvent.click(screen.getAllByRole("option")[1]);
    expect([...went()]).toEqual([["by", "works"]]);
  });

  it("plays the list from the row that was pressed, and says where it was played from", async () => {
    show(<RankingsPage page="tracks" />);
    const rows = await screen.findAllByTestId("ranking-row");
    await userEvent.click(within(rows[1]).getByRole("button", { name: /^Play / }));
    await waitFor(() => expect(playTracks).toHaveBeenCalled());
    const ids = RECORDED.tracks.answer.rows.map((r) => r.keys.track.id.replace("t:", ""));
    expect(tracks.byIds).toHaveBeenCalledWith(ids.slice(1));
    expect(playTracks).toHaveBeenCalledWith(ids.slice(1).map((id) => ({ id })), 0, { shuffle: false, source: { kind: "insights" } }); // prettier-ignore
  });

  it("opens what is behind a row, for the same days", async () => {
    address = "period=last_7";
    show(<RankingsPage page="artists" />);
    const row = (await screen.findAllByTestId("ranking-row"))[0];
    expect(within(row).getByRole("link")).toHaveAttribute("href", expect.stringMatching(/^\/insights\/artists\/.*period=last_7&compare=previous$/));
    await userEvent.click(within(row).getByRole("button", { name: /^More for / }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "What you played of it" }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    await waitFor(() => expect(insights.items).toHaveBeenCalled());
    expect(insights.items.mock.lastCall![0]).toMatchObject({ dataset: "listening", period: { preset: "last_7" }, filters: { field: "artist" } });
  });

  it("has a way on when a filter leaves nothing, and says what a list needs to know", async () => {
    const none = copy<Ranking>("tracks");
    none.answer.rows = [];
    none.answer.totals.plays = { value: 0 };
    played.ranking.mockImplementation(async () => none);
    address = `filter=${encodeURIComponent(JSON.stringify({ field: "device", op: "eq", value: "web" }))}`;
    show(<RankingsPage page="tracks" />);
    await userEvent.click(await screen.findByRole("button", { name: "Remove the filter" }));
    expect(went().get("filter")).toBeNull();
    cleanup();
    address = "by=works";
    none.kind = "works";
    none.answer.totals.plays = { value: 12 };
    show(<RankingsPage page="tracks" />);
    expect(await screen.findByText(/none of yours were/)).toBeInTheDocument();
  });

  it("writes unknown values as unknown, and what has no page without a link", async () => {
    const one = copy<Ranking>("tracks");
    const [row] = one.answer.rows;
    row.keys.track = { id: null, label: "Not known", image: null, detail: null };
    row.drill = null;
    row.values.listened_ms = { value: null };
    row.values.completion_rate = { value: null };
    one.answer.rows = [row];
    played.ranking.mockImplementation(async () => one);
    show(<RankingsPage page="tracks" />);
    const there = await screen.findByTestId("ranking-row");
    expect(there).toHaveTextContent("Time not known");
    expect(within(there).queryByRole("link")).toBeNull();
    expect(within(there).queryByRole("button")).toBeNull();
  });
});

describe("one artist", () => {
  it("says since when and how much, with how much is known beside it", async () => {
    show(<ArtistPage id={ALMA} />);
    expect(await screen.findByTestId("artist-lead")).toHaveTextContent(/^You’ve played Alma Verde 90 times since Dec \d+, 2014, 0\.5% of everything you played\.$/);
    expect(screen.getByTestId("artist-numbers")).toHaveTextContent(/Known for \d+ of \d+/);
    expect(screen.getByTestId("artist-library")).toHaveTextContent("not everything they made");
    expect(screen.getByRole("link", { name: "Compare" })).toHaveAttribute("href", `/insights/artists/compare?period=lifetime&ids=${ALMA}`);
    expect(screen.getByRole("link", { name: "Open in the library" })).toHaveAttribute("href", `/artists/${ALMA}`);
  });

  it("says only what the library has of somebody who wasn't played", async () => {
    played.artist.mockResolvedValue(copy<ArtistData>("artistNew"));
    const { container } = show(<ArtistPage id="long" />);
    expect(await screen.findByTestId("artist-lead")).toHaveTextContent(/^You haven’t played The Extraordinarily Long-Winded Orchestra .* yet\.$/);
    expect(screen.queryByTestId("artist-numbers")).toBeNull();
    expect(screen.getByTestId("artist-library")).toHaveTextContent("12 tracks by them are here, and you haven’t played any yet.");
    expect(screen.queryByText(/fewer than 20 plays/)).toBeNull();
    await expectAccessible(container);
  });

  it("keeps a name written from right to left whole in its sentence", async () => {
    const data = copy<ArtistData>("artist");
    data.artist.label = "فيروز الجديدة";
    played.artist.mockResolvedValue(data);
    show(<ArtistPage id={ALMA} />);
    expect((await screen.findByTestId("artist-lead")).textContent).toContain("\u2068فيروز الجديدة\u2069");
    expect(screen.getByRole("heading", { name: "فيروز الجديدة" })).toBeInTheDocument();
  });
});

describe("comparing artists", () => {
  it("needs two", async () => {
    address = `ids=${ALMA}`;
    show(<ArtistsCompare />);
    expect(await screen.findByText("Choose another artist")).toBeInTheDocument();
    expect(played.artists).not.toHaveBeenCalled();
  });
  it("puts them beside each other, over the same days", async () => {
    await drawn("compare");
    expect(played.artists).toHaveBeenCalledWith([ALMA, TESS], { period: { preset: "lifetime" }, filter: null });
    expect(screen.getByTestId("compare-lead")).toHaveTextContent(/^You played Tessellate most: \d+ plays, then Alma Verde with 90 plays\.$/);
    expect(within(screen.getByTestId("compare-plays")).getAllByRole("cell")[0]).toHaveTextContent(/^90$/);
    expect(within(screen.getByTestId("artists-table")).getByRole("link", { name: "Tessellate" })).toHaveAttribute("href", expect.stringContaining(`/insights/artists/${TESS}`));
  });
  it("doesn't rank what wasn't played", async () => {
    played.artists.mockResolvedValue(copy<ArtistsCompared>("comparedFew"));
    address = `ids=${ALMA}&ids=${TESS}`;
    show(<ArtistsCompare />);
    expect(await screen.findByTestId("compare-lead")).toHaveTextContent("Of them, you only played Alma Verde: 12 plays.");
    cleanup();
    const none = copy<ArtistsCompared>("comparedFew");
    for (const i of none.items) {
      i.figures = i.figures.map((f) => ({ ...f, value: null }));
      i.first_listen = null;
      i.library.tracks_played = 0;
    }
    played.artists.mockResolvedValue(none);
    show(<ArtistsCompare />);
    expect(await screen.findByText("You played none of them yet")).toBeInTheDocument();
    expect(screen.queryByTestId("artists-table")).toBeNull();
  });
});

describe("one album", () => {
  it("says how much of it was heard, and shows the part that is asked for", async () => {
    played.album.mockResolvedValue(copy<AlbumData>("albumPart"));
    address = "tracks=unplayed";
    const { container } = show(<AlbumPage id={ALBUM} />);
    expect(await screen.findByTestId("album-lead")).toHaveTextContent("You’ve heard 2 of the 6 tracks of “Alma Verde, album 1” to the end.");
    const rows = screen.getAllByTestId("album-track");
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveTextContent("Never played");
    await userEvent.click(screen.getByRole("button", { name: "Play what you haven’t heard" }));
    await waitFor(() => expect(tracks.byIds).toHaveBeenCalledWith(RECORDED.albumPart.unplayed));
    await userEvent.click(screen.getByRole("radio", { name: "All" }));
    expect(went().get("tracks")).toBeNull();
    await expectAccessible(container);
  });

  it("puts a missing track on the wishlist, and says so in its place", async () => {
    discovery.addWishlist.mockResolvedValue({ id: "w1", status: "wanted" });
    show(<AlbumPage id={ALBUM} />);
    const missing = await screen.findByTestId("album-missing");
    const add = within(missing).getAllByRole("button", { name: /^Add .* to your wishlist$/ })[0];
    const name = add.getAttribute("aria-label")!.replace(/^Add (.*) to your wishlist$/, "$1");
    await userEvent.click(add);
    expect(discovery.addWishlist).toHaveBeenCalledWith({ title: name, artists: ["Alma Verde"], album: "Alma Verde, album 1" });
    expect(await within(missing).findByRole("status")).toHaveTextContent("On your wishlist");
  });

  it("doesn't offer to request music to people who may not", async () => {
    permissions = ["library.stream"];
    show(<AlbumPage id={ALBUM} />);
    const missing = await screen.findByTestId("album-missing");
    expect(within(missing).queryByRole("button", { name: /^Request / })).toBeNull();
    expect(within(missing).getAllByRole("button", { name: /^Add / }).length).toBeGreaterThan(0);
  });
});

describe("one track", () => {
  it("tells its story newest first, and goes on reading where the rest begins", async () => {
    show(<TrackPage trackKey={MORNING} />);
    const story = await screen.findByTestId("track-story");
    const before = within(story).getAllByRole("listitem").length;
    await userEvent.click(within(story).getByRole("button", { name: /^Show all \d+$/ }));
    const all = within(story).getAllByRole("listitem");
    expect(all).toHaveLength(RECORDED.track.timeline.length);
    await waitFor(() => expect(all[before]).toHaveFocus());
  });
  it("has the song's other recordings, and marks the one this is", async () => {
    show(<TrackPage trackKey={MORNING} />);
    const versions = await screen.findByTestId("track-versions");
    expect(within(versions).getAllByRole("listitem")).toHaveLength(RECORDED.track.versions.length);
    expect(within(versions).getAllByText("This track")).toHaveLength(1);
  });
  it("calls it played less often, and not even that when plays may be missing", async () => {
    const data = copy<TrackData>("track");
    data.lately = { ...data.lately, plays: 0, before: 9, less: true };
    played.track.mockResolvedValue(data);
    show(<TrackPage trackKey={MORNING} />);
    expect(await screen.findByTestId("track-life")).toHaveTextContent("Less often than before");
    cleanup();
    played.track.mockResolvedValue({ ...data, lately: { ...data.lately, less: null } });
    show(<TrackPage trackKey={MORNING} />);
    expect(await screen.findByTestId("track-life")).toHaveTextContent("Plays may be missing, so it can’t be said whether that is less often.");
  });
  it("shows one that was never in the library, or left it", async () => {
    played.track.mockResolvedValue(copy<TrackData>("trackLeft"));
    const { container } = show(<TrackPage trackKey="x:left" />);
    await screen.findByTestId("track-numbers");
    expect(screen.getByText(/Not in your library/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Play" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Open in the library" })).toBeNull();
    await expectAccessible(container);
  });
  it("says only what is known of one nobody played", async () => {
    played.track.mockResolvedValue(copy<TrackData>("trackNew"));
    show(<TrackPage trackKey={MORNING} />);
    expect(await screen.findByTestId("track-lead")).toHaveTextContent("You haven’t played “Morning 1.1” yet.");
    expect(screen.queryByTestId("track-numbers")).toBeNull();
    expect(within(screen.getByTestId("track-versions")).getAllByText("Never played")).toHaveLength(RECORDED.trackNew.versions.length);
  });
});

describe("what isn't finished or wasn't played lately", () => {
  it("plays what is left of an album", async () => {
    show(<UnfinishedAlbums />);
    await userEvent.click(await screen.findByRole("button", { name: /^Play the \d tracks? of Alma Verde, album 1 you haven’t heard to the end$/ }));
    await waitFor(() => expect(tracks.byIds).toHaveBeenCalledWith(RECORDED.unfinished.items[0].unfinished));
  });
  it("says that there is none, with a way on", async () => {
    played.unfinished.mockResolvedValue({ ...copy<Unfinished>("unfinished"), items: [], total: 0, heard_in_full: 60 });
    show(<UnfinishedAlbums />);
    expect(await screen.findByText("No unfinished albums")).toBeInTheDocument();
    expect(screen.getByText("You have heard 60 albums in full.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "See the albums you played" })).toHaveAttribute("href", "/insights/albums");
  });
  it("says of favorites only that they weren't played", async () => {
    show(<UnplayedFavorites />);
    expect(await screen.findByText(/^8 of your 13 favorites haven’t been played for 12 months or longer/)).toBeInTheDocument();
    expect(screen.getByText(/It says nothing about whether you still like them\./)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("combobox", { name: /Not played for/ }));
    await userEvent.click(screen.getByRole("option", { name: "6 months" }));
    expect([...went().keys()]).toEqual(["days"]);
  });
});

describe("taste", () => {
  it("writes each trait with what it rests on, and opens it", async () => {
    show(<TasteProfilePage />);
    const traits = await screen.findByTestId("taste-traits");
    await userEvent.click(within(traits).getAllByRole("button", { name: /show what is behind it$/ })[0]);
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(screen.getByTestId("taste-note")).toHaveTextContent("It says nothing about you as a person.");
    expect(screen.getByTestId("taste-not-measured")).toBeInTheDocument();
  });
  it("gives a reason once when too little was played", async () => {
    taste.profile.mockResolvedValue(copy<TasteProfile>("tasteFew"));
    const { container } = show(<TasteProfilePage />);
    const unknown = await screen.findByTestId("taste-unknown");
    expect(unknown.textContent!.match(/it takes 20/g)).toHaveLength(1);
    expect(screen.queryByTestId("taste-traits")).toBeNull();
    await expectAccessible(container);
  });
  it("starts over from a day", async () => {
    taste.reset.mockResolvedValue({ since: "2026-12-01" });
    show(<TasteProfilePage />);
    const part = await screen.findByTestId("taste-start-over");
    await userEvent.click(within(part).getByRole("button", { name: "Start over" }));
    const dialog = await screen.findByRole("dialog", { name: "Start over" });
    const day = within(dialog).getByLabelText("From this day on");
    await userEvent.clear(day);
    await userEvent.type(day, "2027-01-01");
    await userEvent.click(within(dialog).getByRole("button", { name: "Start over" }));
    expect(within(dialog).getByText("Choose a day that isn’t in the future.")).toBeInTheDocument();
    expect(taste.reset).not.toHaveBeenCalled();
    await userEvent.clear(day);
    await userEvent.type(day, "2026-12-01");
    await expectAccessible(dialog);
    await userEvent.click(within(dialog).getByRole("button", { name: "Start over" }));
    await waitFor(() => expect(taste.reset).toHaveBeenCalledWith("2026-12-01"));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
  it("looks at all plays again when asked to", async () => {
    taste.profile.mockResolvedValue({ ...copy<TasteProfile>("taste"), since: "2026-12-01" });
    taste.undoReset.mockResolvedValue({ since: null });
    show(<TasteProfilePage />);
    expect(await screen.findByText(/only looks at plays from Dec 1, 2026 on/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Look at all plays again" }));
    expect(taste.undoReset).toHaveBeenCalled();
  });
  it("says of a change whether it holds, and never that somebody likes it less", async () => {
    show(<TasteChangesPage />);
    expect(await screen.findByTestId("changes-lead")).toHaveTextContent(/^\d+ lasting changes? and \d+ that may be temporary, compared with Jun \d+, 2026 to Sep \d+, 2026\.$/);
    expect(taste.evolution).toHaveBeenCalledWith(expect.objectContaining({ period: { preset: "last_90" } }));
    expect(screen.getByTestId("changes-less")).toHaveTextContent("It doesn’t say that you like them less.");
    expect(screen.getAllByText("Lasting.").length).toBeGreaterThan(0);
    const recent = screen.getAllByText("May be temporary.")[0].parentElement!;
    expect(recent).toHaveTextContent(/^May be temporary\. It takes two of the last three months with 20 plays each to call it lasting\./);
  });
  it("says when there is too little to compare", async () => {
    taste.evolution.mockResolvedValue(copy<TasteEvolution>("evolutionFew"));
    show(<TasteChangesPage />);
    expect(await screen.findByTestId("changes-lead")).toHaveTextContent("There are too few plays in one of the two times to say what changed.");
    expect(screen.queryByTestId("changes-music")).toBeNull();
  });
  it("counts by plays or by time, as the address says", async () => {
    address = "weight=time";
    show(<TasteDiversityPage />);
    await screen.findByTestId("diversity-repetition");
    expect(taste.diversity).toHaveBeenCalledWith(expect.objectContaining({ weight: "time" }));
    await userEvent.click(screen.getByRole("radio", { name: "Plays" }));
    expect(went().get("weight")).toBeNull();
  });
  it("shows one number for all of it only to those who ask for it", async () => {
    show(<TasteDiversityPage />);
    const off = await screen.findByTestId("diversity-score-off");
    expect(off).toHaveTextContent("A higher one isn’t better");
    const score = { value: { value: 83.2, previous: null, change: null, percent: null }, sentence: "83.2 % of pairs are of different artists and genres.", note: "It isn’t a grade.", over_time: [] } as unknown as TasteDiversity["score"];
    taste.diversity.mockResolvedValue({ ...copy<TasteDiversity>("diversity"), score });
    await userEvent.click(within(off).getByRole("button", { name: "Show the score" }));
    expect(insights.savePreferences).toHaveBeenCalledWith({ diversity_score: true });
    const on = await screen.findByTestId("diversity-score");
    expect(on).toHaveTextContent("83.2% of pairs are of different artists and genres.");
    expect(within(on).getByRole("button", { name: "Don’t show it" })).toBeInTheDocument();
  });
  it("says once that a dozen plays are too few", async () => {
    taste.diversity.mockResolvedValue(copy<TasteDiversity>("diversityFew"));
    const { container } = show(<TasteDiversityPage />);
    expect(await screen.findByTestId("diversity-lead")).toHaveTextContent("There are too few plays in these days to say how they are spread.");
    expect(container.textContent!.match(/It takes 20/g)).toHaveLength(1);
    expect(screen.getByTestId("diversity-numbers")).toHaveTextContent("Not known"); // styles nobody knows, not 0 of them
  });
  it("finds songs by their sound, through the address", async () => {
    await drawn("sound");
    expect(taste.sound).toHaveBeenCalledWith(expect.objectContaining({ sound: { bpm_min: 100, energy_level: "medium" } }));
    expect(within(screen.getByTestId("sound-found")).getByRole("status")).toHaveTextContent(/^100 BPM or faster, medium energy\. \d+ songs, /);
    const to = screen.getByLabelText("To BPM");
    await userEvent.clear(to);
    await userEvent.type(to, "90");
    await userEvent.click(screen.getByRole("button", { name: "Find songs" }));
    expect(to).toBeInvalid(); // slower than where it starts
    expect(router.replace).not.toHaveBeenCalled();
    await userEvent.clear(to);
    await userEvent.type(to, "140");
    await userEvent.click(screen.getByRole("button", { name: "Find songs" }));
    expect(went().get("bpm_max")).toBe("140");
  });
  it("has a way on from days without a play", async () => {
    const none = copy<TasteSound>("soundFew");
    for (const f of none.features) Object.assign(f, { plays: 0, enough_data: false });
    taste.sound.mockResolvedValue(none);
    show(<TasteSoundPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Show all time" }));
    expect(went().get("period")).toBe("lifetime");
  });
});

describe("discovery", () => {
  it("says what was new, and that nothing is known about where it came from", async () => {
    show(<DiscoveryPage />);
    expect(await screen.findByTestId("discovery-lead")).toHaveTextContent("224 songs and 13 artists were new to you in 2015: 88% of the songs you played.");
    expect(screen.getByText(/^It isn’t known where in Sonara you first played these songs\./)).toBeInTheDocument();
  });
  it("has a way on when nothing was played", async () => {
    taste.discovery.mockResolvedValue(copy<Discovery>("discoveryNone"));
    show(<DiscoveryPage />);
    expect(await screen.findByText("Nothing played in these days")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show all time" })).toBeInTheDocument();
  });
  it("steers recommendations only when somebody turns that on, and says what it does", async () => {
    show(<RecommendationsPage />);
    const part = await screen.findByTestId("recommendations-learning");
    const turn = within(part).getByRole("switch", { name: "Let this steer what is recommended to me" });
    expect(turn).not.toBeChecked();
    expect(part).toHaveTextContent("gets half the room");
    await userEvent.click(turn);
    expect(insights.savePreferences).toHaveBeenCalledWith({ learn_from_outcomes: true });
  });
  it("doesn't offer it where nothing is remembered", async () => {
    const data = copy<Recommendations>("recommendations");
    data.recording = { ...data.recording, on: false };
    taste.recommendations.mockResolvedValue(data);
    show(<RecommendationsPage />);
    expect(within(await screen.findByTestId("recommendations-learning")).getByRole("switch")).toBeDisabled();
  });
  it("says what fills the page before anything was recommended", async () => {
    taste.recommendations.mockResolvedValue(copy<Recommendations>("recommendationsNone"));
    show(<RecommendationsPage />);
    expect(await screen.findByText("No recommendations are remembered yet")).toBeInTheDocument();
  });
});

describe("achievements", () => {
  it("has each with its day, marks the new ones as seen and keeps showing which they were", async () => {
    const data = copy<Achievements>("achievements");
    data.items[0].seen = false;
    for (const i of data.items.slice(1)) i.seen = true;
    achievements.list.mockResolvedValue(data);
    show(<AchievementsPage />);
    const rows = await screen.findAllByTestId("achievement");
    expect(rows).toHaveLength(data.items.length);
    await waitFor(() => expect(achievements.seen).toHaveBeenCalledWith([data.items[0].id], expect.anything()));
    expect(achievements.seen).toHaveBeenCalledTimes(1);
    expect(within(rows[0]).getByText("New")).toBeInTheDocument();
    expect(within(rows[0]).getByText("Dec 13, 2026")).toHaveAttribute("datetime", "2026-12-13");
    await userEvent.click(within(rows[0]).getByRole("button", { name: "That day: what you played on Dec 13, 2026" }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
  });
  it("shares one only when it's a plain count, and leads to the place for that", async () => {
    const data = copy<Achievements>("achievements");
    data.items[0].outside = true;
    data.items[1].outside = false;
    achievements.list.mockResolvedValue(data);
    show(<AchievementsPage />);
    const rows = await screen.findAllByTestId("achievement");
    expect(await within(rows[0]).findByRole("link", { name: /^Share / })).toHaveAttribute("href", `/insights/shared?make=achievement&subject=${data.items[0].id}`);
    expect(within(rows[1]).queryByRole("link", { name: /^Share / })).toBeNull();
  });
  it("goes on with earlier ones, and with one kind", async () => {
    show(<AchievementsPage />);
    await screen.findAllByTestId("achievement");
    achievements.list.mockResolvedValue({ ...copy<Achievements>("achievements"), items: [{ ...copy<Achievements>("achievements").items[0], id: "older", reached_on: "2019-02-03" }], next_cursor: null });
    await userEvent.click(screen.getByRole("button", { name: "Show earlier ones" }));
    expect(await screen.findByRole("heading", { name: "2019" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show earlier ones" })).toBeNull();
    await userEvent.click(screen.getByRole("combobox", { name: "Which achievements" }));
    await userEvent.click(screen.getByRole("option", { name: /^Listening time/ }));
    expect(went().get("family")).toBe("hours");
  });
  it("can be turned off, and on again", async () => {
    show(<AchievementsPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Turn them off" }));
    expect(insights.savePreferences).toHaveBeenCalledWith({ achievements: false });
    cleanup();
    achievements.list.mockResolvedValue({ ...copy<Achievements>("achievements"), enabled: false, items: [] });
    show(<AchievementsPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Turn them on" }));
    expect(insights.savePreferences).toHaveBeenLastCalledWith({ achievements: true });
  });
  it("says that they are still being counted", async () => {
    achievements.list.mockResolvedValue(copy<Achievements>("achievementsWaiting"));
    const { container } = show(<AchievementsPage />);
    expect(await screen.findByText("Not counted yet")).toBeInTheDocument();
    await expectAccessible(container);
  });
});

describe("to Time Machine, and from something's own page", () => {
  const links = { available: true, reason: null, period: { from: "2015-01-01", end: "2015-12-31", label: "2015" }, basis: { recorded_plays: 12, imported_plays: 3 }, experiences: [{ key: "year", label: "Your 2015", config: { kind: "year", year: 2015 } }] };
  it("asks for nothing before the menu is opened, and makes only the soundtrack that is chosen", async () => {
    taste.timeMachine.mockResolvedValue(links);
    mixes.generate.mockResolvedValue({ job_id: "j1", status: "queued" });
    show(<SoundtrackMenu period={{ spec: "year:2015" }} />);
    expect(taste.timeMachine).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Time Machine" }));
    expect(await screen.findByText("2015: 12 recorded plays and 3 imported ones")).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "See these days on the timeline" })).toHaveAttribute("href", "/time-machine/timeline?view=range&from=2015-01-01&to=2015-12-31");
    await userEvent.click(screen.getByRole("menuitem", { name: "Your 2015" }));
    expect(mixes.generate).toHaveBeenCalledWith({ kind: "year", year: 2015 });
  });
  it("says why when it's turned off", async () => {
    taste.timeMachine.mockResolvedValue({ ...links, available: false, reason: "off", experiences: [] });
    show(<SoundtrackMenu period={{ preset: "last_30" }} />);
    await userEvent.click(screen.getByRole("button", { name: "Time Machine" }));
    expect(await screen.findByText(/^Time Machine is turned off for you\./)).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Open Time Machine’s settings" })).toBeInTheDocument();
  });
  it("leads to what one played of it, while Insights is on", () => {
    show(<YourListeningLink kind="album" id={ALBUM} />);
    expect(screen.getByRole("link", { name: "Your listening" })).toHaveAttribute("href", `/insights/albums/${ALBUM}`);
    cleanup();
    on = false;
    show(<YourListeningLink kind="album" id={ALBUM} />);
    expect(screen.queryByRole("link", { name: "Your listening" })).toBeNull();
  });
});

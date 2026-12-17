import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render as rtlRender, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiError } from "@/lib/api/errors";
import type { Analysis, Compatibility } from "@/lib/blend/compatibility";
import { blendDetail, blendItem } from "@/lib/blend/fixtures";
import type { TasteAnswer, TasteProfile } from "@/lib/blend/taste";
import { CompatibilityPage } from "../compatibility/compatibility-page";
import { TastePage } from "../taste/taste-page";

const { taste, compat, blends, save, toast } = vi.hoisted(() => ({
  taste: { get: vi.fn(), rebuild: vi.fn(), export: vi.fn(), extensions: vi.fn() },
  compat: { get: vi.fn(), analysis: vi.fn() },
  blends: { options: vi.fn(), preferences: vi.fn(), savePreferences: vi.fn() },
  save: vi.fn(),
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/blends/taste" }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me", permissions: ["library.stream", "playlists.create"] } }), useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "playlists.create"] }) }));
vi.mock("@/components/library/like-button", () => ({ LikeButton: () => null }));
vi.mock("@/components/library/track-menu", () => ({ TrackMenuItems: () => null, AddToPlaylistSub: () => null, AddToPlaylistItems: () => null }));
vi.mock("@/components/modules/module-action-items", () => ({ ModuleActionItems: () => null }));
vi.mock("@/lib/vault/download", () => ({ saveTextFile: save }));
vi.mock("@/lib/blend/taste", async (original) => {
  const actual = await original<typeof import("@/lib/blend/taste")>();
  return { ...actual, tasteApi: taste };
});
vi.mock("@/lib/blend/compatibility", async (original) => {
  const actual = await original<typeof import("@/lib/blend/compatibility")>();
  return { ...actual, compatibilityApi: compat };
});
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});

const render = (ui: ReactElement) =>
  rtlRender(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } })}>
      <TooltipProvider>{ui}</TooltipProvider>
    </QueryClientProvider>,
  );

const share = (id: string, name: string, s: number) => ({ id, name, share: s });
const window_ = {
  artists: [share("a1", "Nina Simone", 0.4)],
  albums: [],
  genres: [share("g1", "Jazz", 0.6)],
  subgenres: [],
  decades: [share("1960", "1960s", 0.5)],
  languages: [],
  moods: [],
  version_types: [],
  plays: 120,
  listened_ms: 3_600_000,
  sound: { energy: 0.62, bpm: 118, analyzed: 0.4 },
};
const profile: TasteProfile = {
  summary: ["Mostly jazz lately."],
  basis: { source: "time_machine", description: "Your listening history, as Time Machine counts it.", plays: 4210, plays_year: 320, likes: 12, first_on: "2021-03-03", last_on: "2027-01-30", imported: false, warnings: [{ code: "history_paused", message: "Your listening history is paused, so new plays aren't counted." }] },
  now: { ...window_, days: 45 },
  long_term: { ...window_, genres: [share("g2", "Soul", 0.5)] },
  chosen: { artists: [share("a9", "Chosen Artist", 1)], albums: [], genres: [], subgenres: [] },
  known: { genres: 0.8, decades: 1, languages: 0.2, moods: 0 },
  habits: { completion: 0.9, skips: 0.05, repeats: 0.3, discovery: 0.1, diversity: 0.7, plays_per_day: 14.2 },
  versions: { mode: "prefer_original", explicit: "clean", preferred: [], excluded: [{ id: "live", name: "Live" }] },
  likes: { tracks: 10, albums: 1, artists: 1, genres: 0 },
  dislikes: { tracks: 2, albums: 0, artists: 0, genres: 0 },
  tracks: { strongest: [blendItem(1)], discovered: [], forgotten: [] },
};
const ready = (over: Partial<TasteAnswer> = {}): TasteAnswer => ({ status: "ready", built_at: "2027-01-30T10:00:00Z", stale: true, confidence: 0.3, enough: false, hint: { code: "little", message: "There isn't much to go by yet." }, profile, ...over });

const word = (id: string, label: string) => ({ id, label, description: "" });

beforeEach(() => {
  for (const group of [taste, compat, blends]) for (const fn of Object.values(group)) fn.mockReset();
  save.mockReset();
  for (const fn of Object.values(toast)) fn.mockReset();
  blends.options.mockResolvedValue({ switches: [word("artists", "Artists"), word("modules", "Modules")], notification_kinds: [], statuses: [], types: [] });
  blends.preferences.mockResolvedValue({ allow_invites: true, sharing: {}, notify: {}, quiet_hours: { enabled: false, start: "22:00", end: "07:00" }, modules: [] });
  taste.extensions.mockResolvedValue({
    kinds: [
      { id: "taste_profile", label: "Taste profile", description: "", single: false, personal: true },
      { id: "strategy", label: "Strategy", description: "", single: true, personal: false },
    ],
    items: [
      { module_id: "lastfm", module_name: "Last.fm tags", key: "tags", kind: "taste_profile", label: "Tags from Last.fm", description: "Adds tags.", fields: {}, on: false },
      { module_id: "mix", module_name: "Mixer", key: "order", kind: "strategy", label: "Mixer order", description: "", fields: {}, on: null },
    ],
  });
});

describe("My taste", () => {
  it("shows the profile in words and numbers, now beside the long term, and says when there's not enough yet", async () => {
    taste.get.mockResolvedValue(ready());
    render(<TastePage />);
    expect(await screen.findByTestId("taste-summary")).toHaveTextContent("Mostly jazz lately.");
    expect(screen.getByTestId("taste-not-enough")).toHaveTextContent("There isn't much to go by yet.");
    expect(screen.getByTestId("taste-freshness")).toHaveTextContent("Newer listening isn’t counted yet.");
    expect(screen.getByTestId("taste-basis")).toHaveTextContent("4,210 plays in all, 320 in the last 12 months, 12 likes and good ratings.");
    expect(screen.getByTestId("taste-basis")).toHaveTextContent("Your listening history is paused");
    const genres = screen.getByTestId("taste-genres");
    expect(within(genres).getByRole("list", { name: "Genres now" })).toHaveTextContent("Jazz");
    expect(within(genres).getByRole("list", { name: "Genres over the years" })).toHaveTextContent("Soul");
    expect(genres).toHaveTextContent("Known for 80% of your plays.");
    expect(screen.getByTestId("taste-sound")).toHaveTextContent("62 of 100");
    expect(screen.getByTestId("taste-sound")).toHaveTextContent("118 beats a minute");
    expect(screen.getByTestId("taste-versions")).toHaveTextContent("The original first");
    expect(screen.getByTestId("taste-versions")).toHaveTextContent("The clean version first");
    expect(screen.getByTestId("taste-habits")).toHaveTextContent("Played again");
    expect(screen.getByTestId("taste-tracks-strongest")).toHaveTextContent("Song t1");
  });

  it("builds it again", async () => {
    taste.get.mockResolvedValue(ready({ enough: true, hint: null }));
    taste.rebuild.mockResolvedValue({ job: { id: "j" } });
    render(<TastePage />);
    await userEvent.click(await screen.findByTestId("taste-rebuild"));
    await waitFor(() => expect(taste.rebuild).toHaveBeenCalled());
    expect(toast.success).toHaveBeenCalled();
    expect(screen.queryByTestId("taste-not-enough")).toBeNull();
  });

  it("offers to build a profile that isn't there", async () => {
    taste.get.mockResolvedValue({ status: "none", built_at: null, stale: false, confidence: 0, enough: false, hint: { code: "not_built", message: "Your profile hasn't been built yet." }, profile: null });
    render(<TastePage />);
    expect(await screen.findByText("Your taste profile isn’t built yet")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Build it" })).toBeInTheDocument();
    expect(screen.queryByTestId("taste-download")).toBeNull();
  });

  it("downloads the document with only what was chosen, for as long as chosen", async () => {
    taste.get.mockResolvedValue(ready());
    taste.export.mockResolvedValue({ format: "sonara-taste-profile" });
    const user = userEvent.setup();
    render(<TastePage />);
    const box = await screen.findByTestId("taste-download");
    expect(box).toHaveTextContent("Never in it: your name, plays, dates of plays, files, or ids of this server’s music.");
    await user.click(within(box).getByRole("checkbox", { name: "Artists" }));
    await user.click(within(box).getByRole("checkbox", { name: "Genres" }));
    expect(within(box).getByRole("alert")).toHaveTextContent("Choose artists, tracks or genres");
    expect(screen.getByTestId("taste-download-button")).toBeDisabled();
    await user.click(within(box).getByRole("checkbox", { name: "Tracks" }));
    const days = within(box).getByLabelText("Valid for");
    await user.clear(days);
    await user.type(days, "7");
    await user.click(screen.getByTestId("taste-download-button"));
    await waitFor(() => expect(taste.export).toHaveBeenCalledWith({ artists: false, tracks: true, genres: false, history: false, historical: false, explicit_preference: false }, 7));
    expect(save).toHaveBeenCalledWith(expect.stringMatching(/^sonara-taste-\d{4}-\d{2}-\d{2}\.json$/), expect.stringContaining("sonara-taste-profile"), "application/json");
  });

  it("lists only the taste extensions and turns one on for yourself", async () => {
    taste.get.mockResolvedValue(ready());
    blends.savePreferences.mockResolvedValue({ allow_invites: true, sharing: {}, notify: {}, quiet_hours: { enabled: false, start: "", end: "" }, modules: ["lastfm"] });
    render(<TastePage />);
    const box = await screen.findByTestId("taste-modules");
    expect(box).toHaveTextContent("only ever gets the taste of people who allow it with the switch “Modules”");
    expect(box).not.toHaveTextContent("Mixer order");
    await userEvent.click(within(box).getByRole("switch", { name: /Tags from Last.fm/ }));
    await waitFor(() => expect(blends.savePreferences).toHaveBeenCalledWith({ modules: ["lastfm"] }));
  });

  it("says when you're offline, with a way to try again", async () => {
    taste.get.mockRejectedValue(new ApiError({ status: 0, code: "network_error", message: "offline" }));
    render(<TastePage />);
    expect(await screen.findByText("You’re offline")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Try again" }).length).toBeGreaterThan(0);
  });
});

// --- compatibility ---------------------------------------------------------------------------------------------------

const ANON = "m-anonymous-0000";
const you = { member_id: "m-you", name: "You", color: 0, you: true };
const ben = { member_id: "m-ben", name: "Ben", color: 1, you: false };
const anonymous = { member_id: null, name: "Participant", color: null, you: false };
const category = (id: string, label: string, score: number | null, over = {}) => ({ id, label, description: "", score, basis: score === null ? null : ("measured" as const), weight: 0.22, reason: score === null ? { code: "too_little", message: "Too little listening to compare." } : null, shared: null, ...over });
const compatibility = (over: Partial<Compatibility> = {}): Compatibility => ({
  score: 64,
  reason: null,
  lowest: 41,
  highest: 78,
  day: "2027-01-30",
  note: "Ben joined",
  categories: [category("artists", "Artists", 72), category("sound", "Sound", null)],
  pairs: [
    { people: [you, ben], score: 70, reason: null, day: "2027-01-30", note: null, categories: [category("artists", "Artists", 72, { shared: { kind: "artists", items: [{ id: "a", name: "Nina Simone" }], hidden: 1 } })] },
    { people: [you, { ...ben, name: "Cleo", member_id: "m-cleo" }], score: null, reason: { code: "not_shared", message: "Cleo doesn't compare her music." }, day: "2027-01-30", note: null, categories: [] },
  ],
  unlisted_pairs: 2,
  participants: 4,
  compared: 3,
  you_allow: true,
  updating: false,
  algorithm_version: 1,
  ...over,
});
const analysis = (over: Partial<Analysis> = {}): Analysis => ({
  participants: 4,
  counted: 3,
  waiting: false,
  reason: null,
  sections: {
    tracks: { items: [{ item: blendItem(1, { reason: null }), everyone: true, people: [you, ben], others: 1 }], hidden: 0 },
    genres: { items: [{ id: "g", name: "Jazz", everyone: false, people: [ben], others: 1 }], hidden: 2 },
    bridges: {
      items: [{ kind: "genre", text: "Soul connects jazz and pop.", about: { id: "soul", name: "Soul" }, sides: [{ people: [ben], others: null, genre: { id: "j", name: "Jazz" }, artist: null }, { people: [anonymous], others: null, genre: { id: "p", name: "Pop" }, artist: null }], moods: [], tracks: [blendItem(2, { reason: null })] }],
      hidden: 0,
    },
    contrasts: { items: [{ kind: "decade", about: { id: "1990", name: "1990s" }, text: "Ben plays more 1990s.", more: { people: [ben], others: null }, less: { people: [you], others: null } }], hidden: 0 },
  },
  ...over,
});

describe("Musical compatibility", () => {
  it("shows the score, its range, the categories with what they rest on, and that it's about music", async () => {
    compat.get.mockResolvedValue(compatibility());
    compat.analysis.mockResolvedValue(analysis());
    render(<CompatibilityPage blend={blendDetail({ participants: 4 })} />);
    const score = await screen.findByTestId("compatibility-score");
    expect(score).toHaveTextContent("64 of 100");
    expect(screen.getByTestId("compatibility-range")).toHaveTextContent("Pairs go from 41 to 78.");
    expect(score).toHaveTextContent("As of Jan 30, 2027. Ben joined.");
    expect(screen.getByTestId("compatibility-coverage")).toHaveTextContent("3 of 4 participants are in the score.");
    expect(screen.getByTestId("compatibility-about")).toHaveTextContent("It says nothing about the people.");
    const categories = screen.getByTestId("compatibility-categories");
    expect(categories).toHaveTextContent("From listening · counts for 22% of the score");
    expect(categories).toHaveTextContent("Too little listening to compare.");
  });

  it("lists the pairs you may see, those without a score and why, and how many aren't listed", async () => {
    compat.get.mockResolvedValue(compatibility());
    compat.analysis.mockResolvedValue(analysis());
    render(<CompatibilityPage blend={blendDetail({ participants: 4 })} />);
    const pairs = await screen.findAllByTestId("compatibility-pair");
    expect(pairs[0]).toHaveTextContent("Ben");
    expect(pairs[0]).toHaveTextContent("70 of 100");
    expect(pairs[0]).toHaveTextContent("Nina Simone. 1 more is hidden by your library restrictions.");
    expect(pairs[1]).toHaveTextContent("No score");
    expect(pairs[1]).toHaveTextContent("Cleo doesn't compare her music.");
    expect(screen.getByTestId("compatibility-unlisted")).toHaveTextContent("2 more pairs are in the score but not listed");
  });

  it("says when your own switch is off", async () => {
    compat.get.mockResolvedValue(compatibility({ you_allow: false }));
    compat.analysis.mockResolvedValue(analysis());
    render(<CompatibilityPage blend={blendDetail({ participants: 4 })} />);
    expect(await screen.findByTestId("compatibility-you-off")).toHaveTextContent("You turned musical compatibility off in this Blend");
  });

  it("shows the analysis with Play and Save, bridges naming both sides and contrasts, and never an anonymous id", async () => {
    compat.get.mockResolvedValue(compatibility());
    compat.analysis.mockResolvedValue(analysis());
    const { container } = render(<CompatibilityPage blend={blendDetail({ participants: 4 })} />);
    const tracks = await screen.findByTestId("analysis-tracks");
    expect(tracks).toHaveTextContent("Everyone in it enjoys this");
    expect(within(tracks).getByRole("button", { name: "Play Tracks you enjoy together" })).toBeInTheDocument();
    expect(screen.getByTestId("analysis-counted")).toHaveTextContent("From the taste of 3 of 4 participants.");
    expect(screen.getByTestId("analysis-genres")).toHaveTextContent("2 more are hidden by your library restrictions.");
    expect(screen.getByTestId("analysis-bridge-sides")).toHaveTextContent("Between Ben (Jazz) and Participant (Pop)");
    expect(screen.getByTestId("analysis-contrast")).toHaveTextContent("Ben plays more 1990s.");
    expect(container.innerHTML).not.toContain(ANON);
  });

  it("says why there is no score, and that the analysis is still waiting", async () => {
    compat.get.mockResolvedValue(compatibility({ score: null, lowest: null, highest: null, reason: { code: "waiting", message: "Waiting for everyone's taste." }, updating: true, categories: [], pairs: [], unlisted_pairs: 0 }));
    compat.analysis.mockResolvedValue({ participants: 2, counted: null, waiting: true, reason: { code: "waiting", message: "Still reading." }, sections: {} });
    render(<CompatibilityPage blend={blendDetail()} />);
    expect(await screen.findByTestId("compatibility-no-score")).toHaveTextContent("Waiting for everyone's taste.");
    expect(screen.getByText("A new comparison is on its way.")).toBeInTheDocument();
    expect(await screen.findByText("Still comparing")).toBeInTheDocument();
  });

  it("says when Blend is turned off on the server", async () => {
    compat.get.mockRejectedValue(new ApiError({ status: 409, code: "blends_disabled", message: "off" }));
    compat.analysis.mockRejectedValue(new ApiError({ status: 409, code: "blends_disabled", message: "off" }));
    render(<CompatibilityPage blend={blendDetail()} />);
    expect((await screen.findAllByText("Blend is turned off on this server")).length).toBeGreaterThan(0);
  });
});

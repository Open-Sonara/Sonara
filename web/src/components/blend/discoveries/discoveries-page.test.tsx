import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { BLEND_ID, blendAccess, blendDetail, blendItem, blendReference } from "@/lib/blend/fixtures";
import type { Discovery, DiscoveriesAnswer } from "@/lib/blend/discoveries";
import type { BlendDetail, BlendJob } from "@/lib/blend/types";
import { BlendDiscoveriesPage, lastSearchWarnings } from "./discoveries-page";

let blend: BlendDetail;
let permissions: string[];
const { blends, discoveries, votes, toast } = vi.hoisted(() => ({
  blends: { jobs: vi.fn(), options: vi.fn() },
  discoveries: { list: vi.fn(), search: vi.fn(), reject: vi.fn(), unreject: vi.fn(), save: vi.fn(), request: vi.fn() },
  votes: { votes: vi.fn(), feedback: vi.fn(), suggest: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/components/blend/blend-shell", () => ({ useBlend: () => blend }));
vi.mock("@/lib/library/play", async (original) => ({ ...(await original<typeof import("@/lib/library/play")>()), playTracks: vi.fn(() => true) }));
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});
vi.mock("@/lib/blend/discoveries", async (original) => ({ ...(await original<typeof import("@/lib/blend/discoveries")>()), discoveriesApi: discoveries }));
vi.mock("@/lib/blend/votes", async (original) => ({ ...(await original<typeof import("@/lib/blend/votes")>()), votesApi: votes }));

const OUTSIDE = "d1500000-0000-4000-8000-000000000001";
const outside = (over: Partial<Discovery> = {}): Discovery => ({
  ...blendReference(7, { reason: { code: "similar_artists", text: "Close to what Ben and you play", people: [] } }),
  id: OUTSIDE,
  status: "new",
  source: { id: "lastfm", label: "Last.fm" },
  first_shown_at: "2026-12-16T10:00:00Z",
  in_playlist: false,
  votes: { state: "open", likes: 1, dislikes: 0, eligible: 2 },
  saved: false,
  outside: { recording_id: "r7", year: 1998, artwork_url: null, preview_url: "https://previews.example/7.mp3", links: [{ provider: "musicbrainz", name: "MusicBrainz", url: "https://musicbrainz.org/recording/r7" }] },
  ...over,
});
const local = (over: Partial<Discovery> = {}): Discovery => ({
  ...blendItem(8),
  id: "d1500000-0000-4000-8000-000000000002",
  status: "new",
  source: { id: "library", label: "library" },
  first_shown_at: "2026-12-16T10:00:00Z",
  in_playlist: false,
  votes: { state: "open", likes: 0, dislikes: 0, eligible: 2 },
  saved: false,
  outside: null,
  ...over,
});
const answer = (items: Discovery[], over: Partial<DiscoveriesAnswer> = {}): DiscoveriesAnswer => ({ items, hidden: 0, next_cursor: null, can_reject: true, job: null, ...over });
const job = (over: Partial<BlendJob>): BlendJob => ({
  id: "j1",
  blend_id: BLEND_ID,
  kind: "discover",
  label: "Looking for new music",
  status: "completed",
  trigger: "manual",
  origin: "user",
  yours: true,
  step: null,
  waiting_for: null,
  progress: {},
  result: {},
  error: null,
  cancel_requested: false,
  can_cancel: false,
  next_attempt_at: null,
  created_at: "2026-12-16T10:00:00Z",
  started_at: null,
  finished_at: "2026-12-16T10:01:00Z",
  ...over,
});

function show() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <BlendDiscoveriesPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  for (const fn of [...Object.values(blends), ...Object.values(discoveries), ...Object.values(votes), ...Object.values(toast)]) fn.mockReset();
  blend = blendDetail({ has_playlist: true });
  permissions = ["library.stream", "acquisition.request", "collections.use"];
  blends.jobs.mockResolvedValue({ items: [] });
  votes.votes.mockResolvedValue({ rule: null, items: [], hidden: 0 });
  discoveries.list.mockResolvedValue(answer([outside(), local()]));
});

describe("discoveries", () => {
  it("says where a discovery is, why it was found and how many like it, without names", async () => {
    show();
    const [first, second] = await screen.findAllByTestId("blend-discovery");
    expect(first).toHaveTextContent("Gone 7 by Someone 7 · 1998");
    expect(within(first).getByTestId("blend-discovery-where")).toHaveTextContent("Not in your library · known to MusicBrainz · found by Last.fm");
    expect(first).toHaveTextContent("Close to what Ben and you play");
    expect(first).toHaveTextContent("1 person likes it so far, of 2 who vote.");
    const link = within(first).getByRole("link", { name: /Open in MusicBrainz/ });
    expect(link).toHaveAttribute("target", "_blank");
    expect(within(first).getByRole("button", { name: "Preview Gone 7 by Someone 7" })).toBeInTheDocument();
    expect(within(second).getByTestId("blend-discovery-where")).toHaveTextContent("In your library · found in the library");
    expect(within(second).getByRole("button", { name: "Play Song t8 by Artist t8" })).toBeInTheDocument();
    expect(within(second).queryByRole("button", { name: /Request it|wishlist/ })).toBeNull();
  });

  it("says what a request does before it's made, by what the account may do", async () => {
    discoveries.request.mockResolvedValue({ state: "requested", id: "w1", message: null, status: "requested" });
    const { unmount } = show();
    let card = (await screen.findAllByTestId("blend-discovery"))[0];
    const request = within(card).getByRole("button", { name: "Request it" });
    expect(request).toHaveAccessibleDescription("It’s requested in your name, with your limits and quality rules. Nobody here is told who asked.");
    await userEvent.click(request);
    await waitFor(() => expect(discoveries.request).toHaveBeenCalledWith(BLEND_ID, OUTSIDE));
    expect(toast.success).toHaveBeenCalledWith("Requested.");
    unmount();

    permissions = ["library.stream"];
    show();
    card = (await screen.findAllByTestId("blend-discovery"))[0];
    expect(within(card).getByRole("button", { name: "Put it on my wishlist" })).toHaveAccessibleDescription(/can’t request music, so it goes on your wishlist/);
    expect(within(card).queryByRole("button", { name: /Add to a collection/ })).toBeNull();
  });

  it("turns one down for the Blend, and also for you when you choose it", async () => {
    discoveries.reject.mockResolvedValue({ id: OUTSIDE, status: "rejected" });
    show();
    const card = (await screen.findAllByTestId("blend-discovery"))[0];
    await userEvent.click(within(card).getByRole("button", { name: "Turn down…" }));
    const dialog = await screen.findByRole("dialog", { name: "Turn it down" });
    expect(within(dialog).getByRole("checkbox", { name: "For this Blend" })).toBeChecked();
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "Also for me" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Turn it down" }));
    await waitFor(() => expect(discoveries.reject).toHaveBeenCalledWith(BLEND_ID, OUTSIDE, { for_blend: true, for_me: true }));
    expect(toast.success).toHaveBeenCalledWith("Turned down for this Blend.");
  });

  it("only offers turning it down for yourself to someone who may not decide for the Blend", async () => {
    discoveries.list.mockResolvedValue(answer([outside()], { can_reject: false }));
    discoveries.reject.mockResolvedValue({ id: OUTSIDE, status: "new" });
    show();
    const card = (await screen.findAllByTestId("blend-discovery"))[0];
    await userEvent.click(within(card).getByRole("button", { name: "Turn down…" }));
    const dialog = await screen.findByRole("dialog", { name: "Turn it down" });
    expect(within(dialog).queryByRole("checkbox", { name: "For this Blend" })).toBeNull();
    expect(within(dialog).getByRole("checkbox", { name: "Also for me" })).toBeChecked();
    await userEvent.click(within(dialog).getByRole("button", { name: "Turn it down" }));
    await waitFor(() => expect(discoveries.reject).toHaveBeenCalledWith(BLEND_ID, OUTSIDE, { for_blend: false, for_me: true }));
    expect(toast.success).toHaveBeenCalledWith("Sonara won’t suggest it to you again.");
  });

  it("shows the last search's notes and when a new search is possible", async () => {
    blends.jobs.mockResolvedValue({ items: [job({ result: { warnings: [{ code: "provider_unavailable", message: "Last.fm didn’t answer; its suggestions are missing this time." }] } })] });
    discoveries.search.mockRejectedValue(new ApiError({ status: 409, code: "blend_refresh_too_soon", message: "Too soon.", details: { retry_at: "2099-01-01T12:00:00Z" } }));
    show();
    expect(await screen.findByRole("list", { name: "About the last search" })).toHaveTextContent("Last.fm didn’t answer");
    await userEvent.click(screen.getByTestId("blend-discover"));
    expect(await screen.findByText(/Sonara just looked. You can ask again from/)).toBeInTheDocument();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("takes a turned-down discovery back, and changes nothing in an archived Blend", async () => {
    discoveries.list.mockResolvedValue(answer([outside({ status: "rejected" })]));
    discoveries.unreject.mockResolvedValue({ id: OUTSIDE, status: "new" });
    const { unmount } = show();
    let card = (await screen.findAllByTestId("blend-discovery"))[0];
    expect(within(card).queryByRole("button", { name: "Turn down…" })).toBeNull();
    await userEvent.click(within(card).getByRole("button", { name: "Take it back" }));
    await waitFor(() => expect(discoveries.unreject).toHaveBeenCalledWith(BLEND_ID, OUTSIDE));
    unmount();

    blend = { ...blend, status: "archived", archived_at: "2026-12-10T00:00:00Z", access: blendAccess(["view", "transfer", "delete"]) };
    discoveries.list.mockResolvedValue(answer([outside()]));
    show();
    card = (await screen.findAllByTestId("blend-discovery"))[0];
    expect(screen.queryByTestId("blend-discover")).toBeNull();
    for (const name of ["Turn down…", "Request it", "Add to the playlist", "Suggest it", "Put it on the watchlist"]) expect(within(card).queryByRole("button", { name })).toBeNull();
    expect(screen.getByTestId("blend-closed-note")).toBeInTheDocument();
  });

  it("says there are no discoveries yet", async () => {
    discoveries.list.mockResolvedValue(answer([]));
    show();
    expect(await screen.findByText("No discoveries yet")).toBeInTheDocument();
    expect(screen.getByText(/You can ask it to look now/)).toBeInTheDocument();
  });
});

describe("the last search's notes", () => {
  it("come from the last discover job that finished", () => {
    const warning = { code: "provider_unavailable", message: "Last.fm didn’t answer." };
    expect(lastSearchWarnings([job({ status: "running" }), job({ result: { warnings: [warning, { nope: 1 }] } }), job({ result: { warnings: [{ code: "old", message: "Old." }] } })])).toEqual([warning]);
    expect(lastSearchWarnings([job({ kind: "generate", result: { warnings: [warning] } })])).toEqual([]);
  });
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { MenuKit } from "@/components/library/menu-kit";
import { ApiError } from "@/lib/api/errors";
import { BLEND_ID, blendAccess, blendDetail, blendItem, blendReference } from "@/lib/blend/fixtures";
import type { BlendPlaylist } from "@/lib/blend/items";
import type { Curated } from "@/lib/blend/playlist";
import type { BlendDetail } from "@/lib/blend/types";
import type { VotesAnswer } from "@/lib/blend/votes";
import { addedReason, BlendPlaylistPage, madeReason } from "./playlist-page";
import { outdatedText } from "./refresh";
import { TrackMenuItems, TrackTools } from "./tools";

let blend: BlendDetail;
const { blends, playlist, votes, toast } = vi.hoisted(() => ({
  blends: { tracks: vi.fn(), options: vi.fn(), jobs: vi.fn() },
  playlist: {
    curated: vi.fn(),
    reorder: vi.fn(),
    remove: vi.fn(),
    pin: vi.fn(),
    unpin: vi.fn(),
    refresh: vi.fn(),
    keep: vi.fn(),
    members: vi.fn(),
    snapshot: vi.fn(),
    changes: vi.fn(),
    saveSnapshotPlaylist: vi.fn(),
    sharedPlaylist: vi.fn(),
    add: vi.fn(),
    alternatives: vi.fn(),
  },
  votes: { votes: vi.fn(), notes: vi.fn(), feedback: vi.fn(), exclude: vi.fn(), suggest: vi.fn(), writeNote: vi.fn(), deleteNote: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => `/blends/${BLEND_ID}/playlist` }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me", permissions: ["library.stream", "playlists.create", "collections.use"] } }), useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }) }));
vi.mock("@/components/blend/blend-shell", () => ({ useBlend: () => blend }));
vi.mock("@/components/library/like-button", () => ({ LikeButton: () => null }));
vi.mock("@/components/library/track-menu", () => ({ TrackMenuItems: () => null, AddToPlaylistSub: () => null, AddToPlaylistItems: () => null }));
vi.mock("@/components/vault/recovery/bin-note", () => ({ RecycleBinNote: () => <span>It goes to the recycle bin.</span> }));
vi.mock("@/lib/library/play", async (original) => ({ ...(await original<typeof import("@/lib/library/play")>()), playTracks: vi.fn(() => true) }));
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});
vi.mock("@/lib/blend/playlist", async (original) => ({ ...(await original<typeof import("@/lib/blend/playlist")>()), playlistApi: playlist }));
vi.mock("@/lib/blend/votes", async (original) => ({ ...(await original<typeof import("@/lib/blend/votes")>()), votesApi: votes }));

const BEN = "b1e4d000-0000-4000-8000-0000000000b2";
const HIDDEN = "b1e4d000-0000-4000-8000-0000000000c3";
const ben = { member_id: BEN, name: "Ben", color: 1, you: false };
const head = {
  id: "5a000000-0000-4000-8000-000000000001",
  number: 3,
  kind: "generated" as const,
  title: null,
  trigger: "manual",
  trigger_label: "Asked for",
  mode: "balanced",
  weighting: "equal",
  created_at: "2026-12-16T10:00:00Z",
  current: true,
  current_from: "2026-12-16T10:00:00Z",
  current_to: null,
  keep: false,
  period: null,
  coverage: null,
  tracks: 4,
  new: 2,
  left: 1,
  duration_ms: 800_000,
  warnings: [],
};
const added1 = blendItem(1, { section: "curated", reason: { code: "curated", text: "Added by Ben", people: [ben] } });
const added2 = blendItem(2, { section: "curated", reason: { code: "curated", text: "Added by a participant", people: [] } });
const answer = (): BlendPlaylist => ({
  snapshot: head,
  shares: { people: [{ ...ben, share: 60, weight: 50 }], hidden: 1 },
  items: [added1, added2, blendItem(3), blendReference(4)],
  hidden: 0,
  skipped: 0,
  warnings: [],
});
const curated = (order = [1, 2], version = 7): Curated => ({
  version,
  added: order.map((n) => ({
    ...(n === 1 ? added1 : added2),
    note: n === 1 ? "For the drive" : null,
    by: n === 1 ? ben : { member_id: null, name: "A participant", color: null, you: false },
    suggested: false,
    hide_name: null,
    in_playlist: true,
  })),
  pinned: [],
  hidden: 0,
  can_curate: true,
});
const rule = { enabled: true, rule: "any", applies_to: "everything" as const, open_days: 7, eligible: 2, needed: 1, can_react: true, can_veto: true, can_approve: false, anonymous: { allowed: true, always: false, note: "With only two people voting, the other one will know it was you." } };
const ballots = (): VotesAnswer => ({
  rule,
  items: [
    {
      key: "t:t3",
      state: "none",
      votable: true,
      closes_at: null,
      totals: { likes: 1, loves: 0, dislikes: 0, skips: 0, more: 0, less: 0, vetoes: 0, approvals: 0, rejections: 0, eligible: 2 },
      you: { reaction: "like", steer: null, veto: null, approval: null, anonymous: true, pending: true },
      named: [],
    },
  ],
  hidden: 0,
});

function show(node: ReactNode = <BlendPlaylistPage />) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <TooltipProvider>{node}</TooltipProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  for (const fn of [...Object.values(blends), ...Object.values(playlist), ...Object.values(votes), ...Object.values(toast)]) fn.mockReset();
  blend = blendDetail({ has_playlist: true, last_generated_at: "2026-12-16T10:00:00Z", snapshot: { id: head.id, number: 3, kind: "generated", trigger: "manual", created_at: head.created_at, warnings: [] } });
  blends.tracks.mockResolvedValue(answer());
  blends.options.mockResolvedValue({ modes: [], weightings: [], triggers: [], availability: [], orders: [], limits: { manual_cooldown_minutes: 0, max_tracks: 500 } });
  blends.jobs.mockResolvedValue({ items: [] });
  playlist.curated.mockResolvedValue(curated());
  votes.votes.mockResolvedValue(ballots());
  votes.notes.mockResolvedValue({ items: [{ key: "t:t3", notes: [{ text: "Great for mornings", by: ben, yours: false, created_at: "2026-12-16T11:00:00Z" }] }] });
});

const addedList = () => screen.findByRole("list", { name: "Added by people" });

describe("a Blend's playlist", () => {
  it("shows who added what with their note, the reason of every track, notes and votes waiting for the update, and no member id", async () => {
    show();
    const list = await addedList();
    await waitFor(() => expect(within(list).getAllByTestId("blend-item-note")[0]).toHaveTextContent("Added by Ben · “For the drive”"));
    const made = screen.getByRole("list", { name: "Made for everyone" });
    const row = within(made).getByTestId("track-row");
    expect(within(row).getByText("3")).toBeInTheDocument();
    expect(within(row).getByTestId("blend-item-note")).toHaveTextContent("Ben plays Artist t3 a lot");
    expect(within(made).getByTestId("blend-reference-reason")).toHaveTextContent("You can’t play it: Not in your library");
    expect(await screen.findByTestId("blend-vote-pending")).toHaveTextContent("Counts with the next update.");
    expect(screen.getByText(/Great for mornings/)).toBeInTheDocument();
    expect(screen.getByTestId("blend-playlist-size")).toHaveTextContent("Playlist 3");
    expect(screen.getByTestId("blend-changes")).toHaveTextContent("2 tracks came in and 1 track left since the last playlist.");
    expect(document.body.innerHTML).not.toContain(BEN);
    expect(document.body.innerHTML).not.toContain(HIDDEN);
  });

  it("moves an added track with Alt and an arrow key, says where it went and keeps focus on it", async () => {
    playlist.reorder.mockImplementation(async () => {
      playlist.curated.mockResolvedValue(curated([2, 1], 8));
      return curated([2, 1], 8);
    });
    show();
    const list = await addedList();
    expect(await screen.findByText(/press Alt with the up or down arrow/)).toBeInTheDocument();
    const first = within(list).getByRole("listitem", { name: "Song t1 by Artist t1" });
    first.focus();
    fireEvent.keyDown(first, { key: "ArrowDown", altKey: true });
    await waitFor(() => expect(playlist.reorder).toHaveBeenCalledWith(BLEND_ID, 7, ["t:t2", "t:t1"]));
    expect(await screen.findByTestId("blend-playlist-live")).toHaveTextContent("Song t1 by Artist t1 moved to place 2 of 2.");
    await waitFor(() => expect(document.activeElement).toHaveAttribute("data-blend-key", "t:t1"));
    expect(within(list).getAllByTestId("track-row").map((r) => r.getAttribute("aria-label"))).toEqual(["Song t2 by Artist t2", "Song t1 by Artist t1"]);
  });

  it("reloads and says so when someone changed the order meanwhile", async () => {
    playlist.reorder.mockRejectedValue(new ApiError({ status: 409, code: "conflict", message: "Changed meanwhile.", details: { current_version: 9 } }));
    show();
    const list = await addedList();
    expect(await screen.findByText(/press Alt with the up or down arrow/)).toBeInTheDocument();
    const first = within(list).getByRole("listitem", { name: "Song t1 by Artist t1" });
    fireEvent.keyDown(first, { key: "ArrowDown", altKey: true });
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/Someone changed the added tracks meanwhile/)));
    await waitFor(() => expect(playlist.curated).toHaveBeenCalledTimes(2));
  });

  it("is read-only when the Blend is archived, and says why", async () => {
    blend = { ...blend, status: "archived", archived_at: "2026-12-10T00:00:00Z", access: blendAccess(["view", "transfer", "delete"]) };
    show();
    const list = await addedList();
    expect(screen.getByTestId("blend-closed-note")).toHaveTextContent("This Blend is archived");
    expect(screen.queryByTestId("blend-add-tracks")).toBeNull();
    expect(screen.queryByTestId("blend-refresh")).toBeNull();
    expect(screen.queryByRole("button", { name: /^Like/ })).toBeNull();
    await waitFor(() => expect(playlist.curated).toHaveBeenCalled());
    expect(screen.queryByText(/press Alt with the up or down arrow/)).toBeNull();
    const first = within(list).getByRole("listitem", { name: "Song t1 by Artist t1" });
    fireEvent.keyDown(first, { key: "ArrowDown", altKey: true });
    expect(playlist.reorder).not.toHaveBeenCalled();
  });

  it("asks for a new playlist and says when that's possible again", async () => {
    playlist.refresh.mockRejectedValue(new ApiError({ status: 409, code: "blend_refresh_too_soon", message: "Too soon.", details: { retry_at: "2099-01-01T12:00:00Z" } }));
    show();
    await userEvent.click(await screen.findByTestId("blend-refresh"));
    expect(await screen.findByText(/You can ask for a new one from/)).toBeInTheDocument();
    expect(screen.getByTestId("blend-refresh")).toBeDisabled();
  });

  it("shows each person's part and the rules in “Why these tracks?”", async () => {
    playlist.snapshot.mockResolvedValue({ ...answer(), rules: { length: { unit: "tracks", value: 50 }, versions: { one_per_work: true, choice: "collective", exclude: [] } } });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Why these tracks?" }));
    expect(await screen.findByText("Up to 50 tracks")).toBeInTheDocument();
    expect(screen.getByText("One version of each song")).toBeInTheDocument();
    expect(screen.getByText("1 person doesn’t show their part.")).toBeInTheDocument();
    expect(screen.getByText("60%")).toBeInTheDocument();
  });
});

describe("the words under a track", () => {
  it("says who added or pinned it", () => {
    expect(addedReason({ ...added1, by: ben, note: "Yes", in_playlist: false })).toBe("Added by Ben · “Yes” · Not in the playlist at the moment: a veto, something left out or a rule keeps it out.");
    expect(addedReason({ ...blendItem(5), reason: null, by: null })).toBe("Added by someone in this Blend");
    const pinned = blendItem(6, { pinned: true });
    const by = new Map([[pinned.key, { ...pinned, note: null, by: null, suggested: false, hide_name: null, in_playlist: true }]]);
    expect(madeReason(pinned, by)).toBe("Ben plays Artist t6 a lot · Pinned by someone in this Blend");
  });
});

/** A menu as plain buttons. */
const kit: MenuKit = {
  Item: ({ children, onSelect, disabled }) => (
    <button type="button" disabled={disabled} onClick={() => onSelect?.(new Event("select"))}>
      {children}
    </button>
  ),
  Separator: () => null,
  Label: ({ children }) => <span>{children}</span>,
  Sub: ({ children }) => <>{children}</>,
  SubTrigger: ({ children }) => <>{children}</>,
  SubContent: ({ children }) => <>{children}</>,
};

describe("a track's menu", () => {
  it("removes an added track after asking, and moves focus to the row that took its place", async () => {
    playlist.remove.mockResolvedValue(curated([2]));
    const data = curated();
    show(
      <TrackTools blend={blend} rule={rule} ballots={new Map()} notes={new Map()} curated={data}>
        <TrackMenuItems item={data.added[0]} kit={kit} place="added" />
        <div tabIndex={-1} data-blend-key="t:t2">
          next row
        </div>
      </TrackTools>,
    );
    expect(screen.getByRole("button", { name: /Move up/ })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: /Remove from the playlist/ }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("leaves the playlist now, for everyone");
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(playlist.remove).toHaveBeenCalledWith(BLEND_ID, "t:t1"));
    await waitFor(() => expect(document.activeElement).toHaveTextContent("next row"));
  });

  it("offers only what the Blend allows this person", async () => {
    const viewer = { ...blend, role: "viewer" as const, access: blendAccess(["view"]) };
    show(
      <TrackTools blend={viewer} rule={{ ...rule, can_react: false, can_veto: false }} ballots={new Map()} notes={new Map()} curated={curated()}>
        <TrackMenuItems item={blendItem(3)} kit={kit} place="made" />
      </TrackTools>,
    );
    expect(screen.queryByRole("button", { name: /Your say/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Leave out/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Pin/ })).toBeNull();
    expect(screen.getByRole("button", { name: /Save to my collections/ })).toBeInTheDocument();
  });

  it("pins a generated track, with or without the name", async () => {
    playlist.pin.mockResolvedValue(curated());
    show(
      <TrackTools blend={blend} rule={rule} ballots={new Map()} notes={new Map()} curated={curated()}>
        <TrackMenuItems item={blendItem(3)} kit={kit} place="made" />
      </TrackTools>,
    );
    await act(async () => {
      await userEvent.click(screen.getByRole("button", { name: /Pin without my name/ }));
    });
    await waitFor(() => expect(playlist.pin).toHaveBeenCalledWith(BLEND_ID, "t:t3", true));
  });
});

describe("what changed since the playlist was made", () => {
  it("says it in the server's words, once each, or plainly when they're unknown", () => {
    const words: Record<string, string> = { joined: "Someone joined", rules: "The rules changed" };
    const label = (id: string) => words[id] ?? null;
    expect(outdatedText([], label)).toBeNull();
    expect(outdatedText(["joined", "rules", "joined"], label)).toBe("Since this playlist was made: someone joined, the rules changed. The next playlist takes it in.");
    expect(outdatedText(["mystery"], label)).toBe("Something changed since this playlist was made. The next playlist takes it in.");
  });
});

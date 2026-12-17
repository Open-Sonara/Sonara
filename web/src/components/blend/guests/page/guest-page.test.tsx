import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiError } from "@/lib/api/errors";
import type { GuestInvitation, GuestMe, GuestTrack, GuestVote } from "@/lib/blend/guest-client";
import { GuestPage } from "./guest-page";

const { api, toast } = vi.hoisted(() => ({
  api: { invitation: vi.fn(), join: vi.fn(), me: vi.fn(), update: vi.fn(), leave: vi.fn(), options: vi.fn(), saveMusic: vi.fn(), importMusic: vi.fn(), tracks: vi.fn(), rate: vi.fn(), votes: vi.fn(), vote: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/blend/guest-client", async (original) => ({ ...(await original<typeof import("@/lib/blend/guest-client")>()), guestApi: api }));

const LINK = "link-token-0123456789-abcdefgh";
const TOKEN = "sbg_gwen";
const UNTIL = "2026-12-24T10:00:00Z";

const invitation = (over: Partial<GuestInvitation> = {}): GuestInvitation => ({
  ref: "r1", name: "Garden party", cover: [], until: UNTIL, full: false, votes: true, consent_version: 3, asked: { attribution: true, compatibility: false }, ...over,
});
const me = (over: Partial<GuestMe> = {}): GuestMe => ({
  blend: { ref: "r1", name: "Garden party", cover: [] },
  name: "Gwen",
  choices: { attribution: false, compatibility: false, anonymous: false },
  until: UNTIL,
  can_vote: true,
  playlist_at: "2026-12-16T10:00:00Z",
  music: { artists: [], genres: [], answers: { discovery: null, energy: null, versions: null, explicit: null, decades: [], languages: [] }, list_tracks: 0, profile: false, ratings: 0 },
  ...over,
});
const track = (over: Partial<GuestTrack> = {}): GuestTrack => ({ ref: "t1", title: "Sand", artists: [{ name: "Aurora Keys", ref: "a1" }], album: "Dunes", cover: null, duration_ms: 185_000, rating: null, for_you: true, ...over });
const refusal = (status: number, code: string, message = "No.", details: Record<string, unknown> | null = null) => new ApiError({ status, code, message, details });
const stored = (over: Record<string, unknown> = {}) => JSON.stringify([{ ref: "r1", name: "Garden party", token: TOKEN, until: UNTIL, mark: "other---", ...over }]);

function open(hash = "") {
  window.history.replaceState(null, "", `/blend-guest${hash}`);
  const client = new QueryClient({ defaultOptions: { queries: { retryDelay: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <TooltipProvider>
        <GuestPage />
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  for (const fn of [...Object.values(api), ...Object.values(toast)]) fn.mockReset();
  api.invitation.mockResolvedValue(invitation());
  api.me.mockResolvedValue(me());
  api.options.mockResolvedValue({ genres: [{ slug: "jazz", name: "Jazz", parent: null }, { slug: "rock", name: "Rock", parent: null }], decades: [1980, 1990], languages: ["en", "ja"] });
  api.tracks.mockResolvedValue({ items: [track()], next: null });
  api.votes.mockResolvedValue({ can_vote: true, items: [] });
});

describe("joining", () => {
  it("shows what the link leads to and what is kept, and stores nothing before the person agrees", async () => {
    open(`#${LINK}`);
    expect(await screen.findByRole("heading", { level: 1, name: "Garden party" })).toBeInTheDocument();
    expect(window.location.hash).toBe("");
    expect(screen.getByText(/Everything you enter is deleted on/)).toBeInTheDocument();
    expect(screen.getByText(/Backups this server made before/)).toBeInTheDocument();
    expect(screen.getByText("Vote on tracks people suggest.")).toBeInTheDocument();
    // what the host asks for is said, and still off
    expect(screen.getByRole("switch", { name: "Show my name beside tracks" })).not.toBeChecked();
    expect(screen.getByText(/would like this on/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Join the Blend" }));
    expect(screen.getByLabelText("Your name")).toHaveAccessibleDescription(/Enter a name, or stay anonymous/);
    expect(screen.getByText(/Agree first/)).toBeInTheDocument();
    expect(api.join).not.toHaveBeenCalled();
    expect(window.localStorage).toHaveLength(0);
  });

  it("joins with exactly what was chosen and keeps the token for this tab only", async () => {
    api.join.mockResolvedValue({ token: TOKEN, me: me() });
    open(`#${LINK}`);
    await userEvent.type(await screen.findByLabelText("Your name"), "  Gwen ");
    await userEvent.click(screen.getByRole("switch", { name: /Compare my music/ }));
    await userEvent.click(screen.getByRole("checkbox", { name: /I agree/ }));
    await userEvent.click(screen.getByRole("button", { name: "Join the Blend" }));
    expect(await screen.findByText(/You’re in as Gwen/)).toBeInTheDocument();
    expect(api.join).toHaveBeenCalledWith({ token: LINK, name: "Gwen", choices: { attribution: false, compatibility: true, anonymous: false }, consent_version: 3 });
    expect(window.localStorage).toHaveLength(0);
    expect(JSON.stringify({ ...window.sessionStorage })).toContain(TOKEN);
    expect(JSON.stringify({ ...window.sessionStorage })).not.toContain(LINK);
    expect(screen.getByRole("heading", { level: 1, name: "Garden party" })).toHaveFocus();
    expect(screen.getByRole("tab", { name: "Your music" })).toHaveAttribute("aria-selected", "true"); // nothing entered yet
  });

  it("sends no name for someone anonymous, and is kept on the device when asked", async () => {
    const hidden = me({ name: "", choices: { attribution: false, compatibility: false, anonymous: true } });
    api.join.mockResolvedValue({ token: TOKEN, me: hidden });
    api.me.mockResolvedValue(hidden);
    open(`#${LINK}`);
    await userEvent.type(await screen.findByLabelText("Your name"), "Gwen");
    await userEvent.click(screen.getByRole("switch", { name: "Show my name beside tracks" }));
    await userEvent.click(screen.getByRole("switch", { name: "Stay anonymous" }));
    expect(screen.getByLabelText("Your name")).toBeDisabled();
    expect(screen.getByRole("switch", { name: "Show my name beside tracks" })).not.toBeChecked();
    await userEvent.click(screen.getByRole("checkbox", { name: /I agree/ }));
    await userEvent.click(screen.getByRole("checkbox", { name: /Remember me/ }));
    await userEvent.click(screen.getByRole("button", { name: "Join the Blend" }));
    expect(await screen.findByText(/You’re in anonymously/)).toBeInTheDocument();
    expect(api.join.mock.calls[0][0]).toMatchObject({ name: "", choices: { attribution: false, anonymous: true } });
    expect(JSON.stringify({ ...window.localStorage })).toContain(TOKEN);
    expect(JSON.stringify({ ...window.sessionStorage })).not.toContain(TOKEN);
  });

  it("asks again when the Blend changed what it asks for", async () => {
    api.join.mockRejectedValue(refusal(409, "blend_consent_required", "This Blend changed what it asks for. Read it again before you join."));
    open(`#${LINK}`);
    await userEvent.type(await screen.findByLabelText("Your name"), "Gwen");
    api.invitation.mockResolvedValue(invitation({ consent_version: 4 }));
    await userEvent.click(screen.getByRole("checkbox", { name: /I agree/ }));
    await userEvent.click(screen.getByRole("button", { name: "Join the Blend" }));
    expect(await screen.findByText(/changed what it asks for/)).toBeInTheDocument();
    await waitFor(() => expect(api.invitation).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("checkbox", { name: /I agree/ })).not.toBeChecked();
    expect(screen.getByLabelText("Your name")).toHaveValue("Gwen");
  });

  it("says when the link is dead or the Blend is full", async () => {
    api.invitation.mockRejectedValue(refusal(404, "blend_invitation_invalid", "This guest link doesn't exist, was used up or taken back, or has expired."));
    const { unmount } = open(`#${LINK}`);
    expect(await screen.findByRole("heading", { name: "This link doesn’t work" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    unmount();
    api.invitation.mockResolvedValue(invitation({ full: true }));
    open(`#${LINK}`);
    expect(await screen.findByText(/This Blend is full/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Join the Blend" })).toBeNull();
  });
});

describe("coming back", () => {
  it("opens the Blend this browser is in, also through the link it joined with", async () => {
    window.localStorage.setItem("sonara.blend-guest", stored());
    const { unmount } = open();
    expect(await screen.findByText(/You’re in as Gwen/)).toBeInTheDocument();
    expect(api.me).toHaveBeenCalledWith(TOKEN, expect.anything());
    unmount();
    window.localStorage.setItem("sonara.blend-guest", stored({ mark: LINK.slice(-8) }));
    open(`#${LINK}`);
    expect(await screen.findByText(/You’re in as Gwen/)).toBeInTheDocument();
    expect(api.invitation).not.toHaveBeenCalled(); // a link used up by now still leads back
  });

  it("doesn't ask someone to join a Blend they are in through another link", async () => {
    window.localStorage.setItem("sonara.blend-guest", stored());
    open(`#${LINK}`);
    expect(await screen.findByText(/You’re in as Gwen/)).toBeInTheDocument();
    expect(api.invitation).toHaveBeenCalledTimes(1);
  });

  it("lets someone in several Blends choose", async () => {
    window.localStorage.setItem("sonara.blend-guest", JSON.stringify([...JSON.parse(stored()), ...JSON.parse(stored({ ref: "r2", name: "Second", token: "sbg_two" }))]));
    open();
    await userEvent.click(await screen.findByRole("button", { name: "Open Second" }));
    await waitFor(() => expect(api.me).toHaveBeenCalledWith("sbg_two", expect.anything()));
    await userEvent.click(await screen.findByRole("button", { name: "Your other Blends" }));
    expect(screen.getByRole("heading", { level: 1, name: "Your Blends" })).toHaveFocus();
  });

  it("forgets an access that ended, and says so", async () => {
    window.localStorage.setItem("sonara.blend-guest", stored());
    api.me.mockRejectedValue(refusal(401, "unauthenticated"));
    open();
    expect(await screen.findByTestId("guest-farewell")).toHaveTextContent("Your access to “Garden party” has ended");
    expect(window.localStorage).toHaveLength(0);
    expect(screen.getByText(/Open the link you were given/)).toBeInTheDocument();
  });

  it("offers deletion while the Blend is closed, but not during maintenance", async () => {
    window.localStorage.setItem("sonara.blend-guest", stored());
    api.me.mockRejectedValue(refusal(409, "blend_archived", "This Blend has ended."));
    api.leave.mockResolvedValue(undefined);
    const { unmount } = open();
    expect(await screen.findByText("This Blend has ended.")).toBeInTheDocument();
    expect(window.localStorage).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Leave and delete what I entered" }));
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Leave and delete" }));
    expect(await screen.findByTestId("guest-farewell")).toHaveTextContent("You left “Garden party”");
    expect(api.leave).toHaveBeenCalledWith(TOKEN);
    expect(window.localStorage).toHaveLength(0);
    unmount();
    window.localStorage.setItem("sonara.blend-guest", stored());
    api.me.mockRejectedValue(refusal(503, "maintenance", "Back at noon."));
    open();
    expect(await screen.findByText("Back at noon.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Leave and delete/ })).toBeNull();
  });
});

describe("in the Blend", () => {
  beforeEach(() => window.sessionStorage.setItem("sonara.blend-guest", stored()));

  it("collects artists, genres and answers and saves them together", async () => {
    api.saveMusic.mockImplementation(async (_token: string, changes: GuestMe["music"]) => me({ music: { ...me().music, ...changes } }));
    open();
    const save = await screen.findByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Add an artist"), "The Sundays{Enter}");
    await userEvent.type(screen.getByLabelText("Add an artist"), "the sundays{Enter}"); // once is enough
    expect(api.saveMusic).not.toHaveBeenCalled();
    await userEvent.click(await screen.findByRole("button", { name: "Aurora Keys" })); // from the playlist
    await userEvent.click(await screen.findByRole("button", { name: "Jazz" }));
    await userEvent.click(screen.getByRole("radio", { name: "Calm" }));
    await userEvent.click(screen.getByRole("button", { name: "1990s" }));
    await userEvent.click(screen.getByRole("button", { name: "Japanese" }));
    expect(screen.getByText("You have changes that aren’t saved.")).toBeInTheDocument();
    // looking at the playlist in between loses nothing
    await userEvent.click(screen.getByRole("tab", { name: "Playlist" }));
    await userEvent.click(screen.getByRole("tab", { name: "Your music" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(api.saveMusic).toHaveBeenCalledWith(TOKEN, {
      artists: [{ name: "The Sundays" }, { name: "Aurora Keys", ref: "a1" }],
      genres: ["jazz"],
      answers: { discovery: null, energy: "calm", versions: null, explicit: null, decades: [1990], languages: ["ja"] },
    });
    expect(await screen.findByText(/^Saved\./)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("brings a list from a file, shows what was read, and removes it", async () => {
    api.importMusic.mockResolvedValue({ kind: "list", tracks: 2, skipped: 1, me: me({ music: { ...me().music, list_tracks: 2 } }) });
    api.saveMusic.mockResolvedValue(me());
    open();
    await screen.findByLabelText("Your list");
    await userEvent.upload(screen.getByTestId("guest-file"), new File(["A - One\nB - Two\n\n"], "songs.txt", { type: "text/plain" }));
    await waitFor(() => expect(screen.getByLabelText("Your list")).toHaveValue("A - One\nB - Two\n\n"));
    expect(api.importMusic).not.toHaveBeenCalled(); // they see it first
    await userEvent.click(screen.getByRole("button", { name: "Use this list" }));
    expect(await screen.findByText(/2 tracks read\. 1 line was left out/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Remove the list" }));
    expect(api.saveMusic).toHaveBeenCalledWith(TOKEN, { clear: ["list"] });
  });

  it("shows what is wrong with a list beside it", async () => {
    api.importMusic.mockRejectedValue(refusal(422, "validation_error", "Check it.", { fields: { text: ["There are no tracks in this list."] } }));
    open();
    await userEvent.type(await screen.findByLabelText("Your list"), "?");
    await userEvent.click(screen.getByRole("button", { name: "Use this list" }));
    await waitFor(() => expect(screen.getByLabelText("Your list")).toHaveAccessibleDescription(/There are no tracks in this list/));
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("rates tracks, takes a rating back, and undoes one that wasn't kept", async () => {
    api.rate.mockResolvedValue(undefined);
    open();
    await userEvent.click(await screen.findByRole("tab", { name: "Playlist" }));
    const rating = within(await screen.findByRole("group", { name: "Rate Sand" }));
    expect(screen.getByText("Aurora Keys · Dunes · 3:05")).toBeInTheDocument();
    expect(screen.getByText("Fits your taste")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /play/i })).toBeNull();
    await userEvent.click(rating.getByRole("button", { name: "Love" }));
    expect(rating.getByRole("button", { name: "Love" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(rating.getByRole("button", { name: "Love" }));
    expect(api.rate.mock.calls).toEqual([[TOKEN, "t1", 5], [TOKEN, "t1", null]]);
    api.rate.mockRejectedValue(refusal(404, "not_found", "This track isn't in the playlist anymore."));
    await userEvent.click(rating.getByRole("button", { name: "Not for me" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This track isn't in the playlist anymore."));
    expect(rating.getByRole("button", { name: "Not for me" })).toHaveAttribute("aria-pressed", "false");
  });

  it("says why there is no playlist yet", async () => {
    api.me.mockResolvedValue(me({ playlist_at: null }));
    api.tracks.mockResolvedValue({ items: [], next: null });
    open();
    await userEvent.click(await screen.findByRole("tab", { name: "Playlist" }));
    expect(await screen.findByText("There is no playlist yet")).toBeInTheDocument();
  });

  it("votes on what is open and shows how votes ended, without numbers", async () => {
    const vote = (over: Partial<GuestVote>): GuestVote => ({ ref: "v1", title: "Open song", artists: [{ name: "B", ref: "b" }], cover: null, version: false, vote: null, outcome: "open", ...over });
    api.votes.mockResolvedValue({ can_vote: true, items: [vote({}), vote({ ref: "v2", title: "Old song", vote: "reject", outcome: "in" })] });
    api.vote.mockResolvedValue(undefined);
    open();
    await userEvent.click(await screen.findByRole("tab", { name: "Votes" }));
    const group = within(await screen.findByRole("group", { name: "Vote on Open song" }));
    await userEvent.click(group.getByRole("button", { name: "For" }));
    expect(api.vote).toHaveBeenCalledWith(TOKEN, "v1", "approve");
    const ended = screen.getByRole("list", { name: "How your votes ended" });
    expect(ended).toHaveTextContent("In the playlist");
    expect(ended).toHaveTextContent("You were against it.");
    await waitFor(() => expect(api.votes).toHaveBeenCalledTimes(2)); // the vote may have settled it
  });

  it("has no votes where guests don't vote", async () => {
    api.me.mockResolvedValue(me({ can_vote: false }));
    open();
    await screen.findByRole("tab", { name: "Playlist" });
    expect(screen.queryByRole("tab", { name: "Votes" })).toBeNull();
    expect(api.votes).not.toHaveBeenCalled();
  });

  it("changes the name and choices, and keeps the access on the device or not", async () => {
    api.update.mockImplementation(async (_token: string, changes: { anonymous: boolean }) => me({ name: changes.anonymous ? "" : "Gwen", choices: { attribution: false, compatibility: false, anonymous: changes.anonymous } }));
    open();
    await userEvent.click(await screen.findByRole("tab", { name: "Privacy" }));
    await userEvent.click(screen.getByRole("switch", { name: "Stay anonymous" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(api.update).toHaveBeenCalledWith(TOKEN, { attribution: false, compatibility: false, anonymous: true });
    expect(await screen.findByText(/You’re in anonymously/)).toBeInTheDocument();
    // back with a name: it has to be given again
    await userEvent.click(screen.getByRole("switch", { name: "Stay anonymous" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByLabelText("Your name")).toHaveAccessibleDescription(/Enter a name/);
    expect(api.update).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("switch", { name: "Remember me on this device" }));
    expect(JSON.stringify({ ...window.localStorage })).toContain(TOKEN);
    expect(window.sessionStorage).toHaveLength(0);
  });

  it("notices while it is used that the access ended", async () => {
    open();
    await screen.findByText(/You’re in as Gwen/);
    api.me.mockRejectedValue(refusal(401, "unauthenticated"));
    api.rate.mockRejectedValue(refusal(401, "unauthenticated"));
    await userEvent.click(screen.getByRole("tab", { name: "Playlist" }));
    await userEvent.click(within(await screen.findByRole("group", { name: "Rate Sand" })).getByRole("button", { name: "Like" }));
    expect(await screen.findByTestId("guest-farewell")).toHaveTextContent("has ended");
    expect(toast.error).not.toHaveBeenCalled();
  });
});

import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { insightsJob, insightsStatus } from "@/lib/insights/fixtures";
import { expectAccessible, refusal, renderWithQueries } from "@/lib/insights/w4/testing";
import type { PlaylistMade } from "@/lib/insights/w4/types";
import { PlaylistButton } from "./playlist-dialog";

let permissions = ["library.stream", "playlists.create", "collections.use"];
const { make, followJob, api, playlists } = vi.hoisted(() => ({ make: vi.fn(), followJob: vi.fn(), api: { status: vi.fn() }, playlists: { list: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/insights/w4/api", () => ({ insightsPlaylistsApi: { make }, followJob }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, playlistsApi: { ...actual.playlistsApi, ...playlists } };
});

const made = (over: Partial<PlaylistMade> = {}): PlaylistMade => ({ status: "ready", job_id: null, kind: "static", name: "March", playlist_id: "p1", collection_id: null, created: true, changed: true, added: 40, without_file: 0, hidden: 0, skipped: 0, rules: null, ...over });
const ITEMS = { items: { dataset: "library", filters: { field: "codec", op: "eq" as const, value: "flac" }, period: { preset: "last_30" as const } } };

beforeEach(() => {
  vi.clearAllMocks();
  permissions = ["library.stream", "playlists.create", "collections.use"];
  api.status.mockResolvedValue(insightsStatus());
  playlists.list.mockResolvedValue({ folders: [], playlists: [{ id: "own", name: "Mine", is_owner: true, kind: "custom" }, { id: "smart", name: "Rules", is_owner: true, kind: "smart" }] });
});
const open = async (source: Parameters<typeof PlaylistButton>[0]["source"] = ITEMS) => {
  renderWithQueries(<PlaylistButton source={source} name="March" count={412} />);
  await userEvent.click(await screen.findByTestId("insights-make-playlist"));
};

describe("Make a playlist", () => {
  it("makes one of what is behind an answer, and says what isn't in it", async () => {
    make.mockResolvedValue(made({ without_file: 3, hidden: 1 }));
    await open();
    expect(screen.getByRole("dialog")).toHaveTextContent("There are 412 recordings behind this.");
    await expectAccessible(screen.getByRole("dialog"));
    const limit = screen.getByRole("textbox", { name: "How many at most" });
    await userEvent.clear(limit);
    await userEvent.type(limit, "9000");
    await userEvent.click(screen.getByTestId("playlist-make"));
    expect(screen.getByRole("alert")).toHaveTextContent("Enter a number from 1 to 5,000.");
    await userEvent.clear(limit);
    await userEvent.type(limit, "40");
    await userEvent.click(screen.getByTestId("playlist-make"));
    const done = await screen.findByTestId("playlist-made");
    expect(make).toHaveBeenCalledWith({ ...ITEMS, kind: "static", limit: 40, name: "March", playable: false });
    expect(done).toHaveTextContent("March has 40 recordings.");
    expect(done).toHaveTextContent("This server has no file of 3 recordings in it.");
    expect(done).toHaveTextContent("One recording your account can’t see was left out.");
    expect(screen.getByRole("link", { name: "Open the playlist" })).toHaveAttribute("href", "/playlists/p1");
    await waitFor(() => expect(screen.getByRole("heading", { name: "The playlist is made" })).toHaveFocus());
  });

  it("fills one of the person's own again", async () => {
    make.mockResolvedValue(made({ created: false, changed: false, name: "Mine", playlist_id: "own" }));
    await open();
    await userEvent.click(await screen.findByRole("combobox", { name: "Where to" }));
    expect(screen.queryByRole("option", { name: "Rules" })).toBeNull(); // rules fill that one
    await userEvent.click(screen.getByRole("option", { name: "Mine" }));
    expect(screen.queryByRole("textbox", { name: "Name" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Fill the playlist" }));
    expect(await screen.findByTestId("playlist-made")).toHaveTextContent("It held the same already.");
    expect(make).toHaveBeenCalledWith({ ...ITEMS, kind: "static", limit: 100, playable: false, into: "own" });
  });

  it("follows the job when it takes longer", async () => {
    make.mockResolvedValue(made({ status: "queued", job_id: "j1", name: null, playlist_id: null, added: null }));
    followJob.mockResolvedValue(insightsJob({ status: "completed", result: { ...made({ kind: "collection", playlist_id: null, collection_id: "c1", skipped: 2 }) } }));
    await open();
    await userEvent.click(screen.getByRole("radio", { name: "A collection" }));
    await userEvent.click(screen.getByRole("button", { name: "Make the collection" }));
    expect(await screen.findByRole("link", { name: "Open the collection" })).toHaveAttribute("href", "/collections/c1");
    expect(screen.getByTestId("playlist-made")).toHaveTextContent("2 recordings were left out: only a name is known.");
  });

  it("says whether one that keeps itself up to date will change", async () => {
    await open({ run_id: "r1", widget: "w1" });
    expect(screen.getByRole("dialog")).toHaveTextContent("filled again every day");
  });
  it("says it of days that are over", async () => {
    await open({ items: { dataset: "listening", period: { spec: "year:2015" } } });
    expect(screen.getByRole("dialog")).toHaveTextContent("The days it’s about stay the same.");
  });

  it("says why it couldn't be made, and stays", async () => {
    make.mockRejectedValue(refusal(409, "conflict", { reason: "no_recordings" }, "There are no tracks behind this."));
    await open();
    await userEvent.click(screen.getByTestId("playlist-make"));
    expect(await screen.findByRole("alert")).toHaveTextContent("There are no tracks behind this.");
  });

  it("isn't there for people who may make nothing, and offers what they may", async () => {
    permissions = ["library.stream", "collections.use"];
    await open();
    expect(screen.getAllByRole("radio")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Make the collection" })).toBeInTheDocument();
  });
  it("isn't there at all without Insights", async () => {
    api.status.mockResolvedValue(insightsStatus({ can_create: false }));
    renderWithQueries(<PlaylistButton source={ITEMS} />);
    await waitFor(() => expect(api.status).toHaveBeenCalled());
    expect(screen.queryByTestId("insights-make-playlist")).toBeNull();
  });
});

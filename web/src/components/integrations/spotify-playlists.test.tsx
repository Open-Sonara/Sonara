import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { SpotifyPlaylist } from "@/lib/api/types";
import { SpotifyPlaylists } from "./spotify-playlists";

const spotifyImport = vi.fn();
const subscribe = vi.fn();
const push = vi.fn();

// Spotify playlist ids are 22 characters.
const link = (id: string) => `https://open.spotify.com/playlist/${id.padEnd(22, "0")}`;
const playlist = (id: string, name: string, can_monitor = true): SpotifyPlaylist => ({
  id,
  name,
  owner_name: "Zoey",
  is_owner: can_monitor,
  collaborative: false,
  track_count: 30,
  image_url: null,
  url: link(id),
  can_monitor,
});
const PLAYLISTS = [
  playlist("dec", "December 2026 Playlist"),
  playlist("nov", "November 2026 Playlist"),
  playlist("jan", "January 2027 Playlist"),
  playlist("road", "Road trip"),
  playlist("theirs", "Someone’s mix", false),
];

vi.mock("@/lib/api/endpoints", () => ({
  spotifyApi: { playlists: () => Promise.resolve({ items: PLAYLISTS }) },
  importsApi: { spotify: (body: unknown) => spotifyImport(body) },
  subscriptionsApi: { create: (body: unknown) => subscribe(body) },
  playlistsApi: {
    list: () => Promise.resolve({ folders: [{ id: "f26", name: "2026 Playlist", parent_id: null, depth: 0, position: "a" }], playlists: [], liked_count: 0 }),
  },
}));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { permissions: ["library.stream", "acquisition.request"] } }) }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  spotifyImport.mockReset().mockImplementation((body: { url: string }) => Promise.resolve({ id: `imp-${body.url.slice(-22, -19)}`, name: "x" }));
  subscribe.mockReset().mockResolvedValue({ id: "s", name: "x" });
  push.mockReset();
});

async function renderList() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <SpotifyPlaylists />
    </QueryClientProvider>,
  );
  await screen.findByText("December 2026 Playlist");
}

const row = (name: string) => screen.getByText(name).closest("li")!;

async function sortByName(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByTestId("folder-picker"));
  await user.click(await screen.findByRole("option", { name: /By playlist name/ }));
  await waitFor(() => expect(within(row("December 2026 Playlist")).getByText(/Goes into 2026 Playlist/)).toBeInTheDocument());
}

describe("SpotifyPlaylists folders", () => {
  it("sorts playlists named after a month into a folder per year and imports the ticked ones there", async () => {
    const user = userEvent.setup();
    await renderList();
    await sortByName(user);
    expect(within(row("January 2027 Playlist")).getByText("Goes into 2027 Playlist (new folder)")).toBeInTheDocument();
    expect(within(row("Road trip")).queryByTestId("spotify-playlist-folder")).toBeNull();
    expect(screen.getByText(/3 playlists named after a month go into 2 folders/)).toBeInTheDocument();

    for (const name of ["December 2026 Playlist", "January 2027 Playlist", "Road trip"]) await user.click(screen.getByRole("checkbox", { name: `Select “${name}”` }));
    expect(screen.getByRole("checkbox", { name: "Select “Someone’s mix”" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Import 3" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/imports"));
    expect(spotifyImport.mock.calls.map(([body]) => body)).toEqual([
      { url: link("dec"), folder_id: "f26" },
      { url: link("jan"), folder_name: "2027 Playlist" },
      { url: link("road") },
    ]);
  });

  it("monitors every readable playlist at once, each in its folder", async () => {
    const user = userEvent.setup();
    subscribe.mockImplementation((body: { name: string }) =>
      body.name === "Road trip" ? Promise.reject(new ApiError({ status: 409, code: "conflict", message: "You are already subscribed to this source." })) : Promise.resolve({ id: "s", name: body.name }),
    );
    await renderList();
    await sortByName(user);
    await user.click(screen.getByRole("checkbox", { name: "Select every playlist that can be imported" }));
    expect(screen.getByText("4 selected")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Monitor 4/ }));

    const dialog = await screen.findByRole("dialog", { name: "Monitor 4 playlists" });
    const sources = within(dialog).getByTestId("subscription-sources");
    expect(within(sources).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "December 2026 Playlist 2026 Playlist",
      "November 2026 Playlist 2026 Playlist",
      "January 2027 Playlist 2027 Playlist (new)",
      "Road tripNo folder",
    ]);
    await user.click(within(dialog).getByRole("button", { name: "Subscribe to 4" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(subscribe.mock.calls.map(([body]) => [body.name, body.folder_id ?? body.folder_name ?? null])).toEqual([
      ["December 2026 Playlist", "f26"],
      ["November 2026 Playlist", "f26"],
      ["January 2027 Playlist", "2027 Playlist"],
      ["Road trip", null],
    ]);
    expect(subscribe.mock.calls[0][0]).toMatchObject({ url: link("dec"), mode: "sync" });
  });

  it("opens the monitor dialog for one playlist with its folder chosen", async () => {
    const user = userEvent.setup();
    await renderList();
    await sortByName(user);
    await user.click(within(row("January 2027 Playlist")).getByRole("button", { name: /Monitor/ }));
    const dialog = await screen.findByRole("dialog", { name: "New subscription" });
    expect(within(dialog).getByRole("textbox", { name: "New folder name" })).toHaveValue("2027 Playlist");
    await user.click(within(dialog).getByRole("button", { name: "Subscribe" }));

    await waitFor(() => expect(subscribe).toHaveBeenCalledTimes(1));
    expect(subscribe.mock.calls[0][0]).toMatchObject({ url: link("jan"), folder_name: "2027 Playlist" });
  });
});

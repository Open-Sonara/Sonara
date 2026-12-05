import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { AddDownloadDialog } from "./add-download-dialog";

const download = vi.fn();
let permissions: string[] = [];
let importer: { enabled: boolean } | undefined = { enabled: true };

vi.mock("@/lib/compilations/split", async (original) => {
  const actual = await original<typeof import("@/lib/compilations/split")>();
  return { ...actual, splitApi: { ...actual.splitApi, download: (body: unknown) => download(body) } };
});
vi.mock("@/lib/auth/auth-provider", () => ({
  useAuth: () => ({ user: { id: "me", permissions } }),
  useCurrentUser: () => ({ id: "me", permissions }),
}));
vi.mock("@/components/compilations/use-compilation-options", async (original) => {
  const actual = await original<typeof import("@/components/compilations/use-compilation-options")>();
  return { ...actual, useCompilationOptions: () => ({ data: importer }) };
});
vi.mock("@/lib/library/use-playlists", () => ({
  usePlaylistsIndex: () => ({
    data: {
      playlists: [
        { id: "road", name: "Road trip", is_owner: true, kind: "custom" },
        { id: "smart", name: "Recently added", is_owner: true, kind: "smart" },
        { id: "synced", name: "Synced mix", is_owner: true, kind: "source_managed" },
        { id: "theirs", name: "Someone else's", is_owner: false, kind: "custom" },
      ],
    },
  }),
}));

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  permissions = ["acquisition.request", "imports.create"];
  importer = { enabled: true };
  download.mockReset().mockResolvedValue({ id: "job", state: "queued", message: null, split: { state: "waiting" } });
});

function renderDialog(onOpenChange = vi.fn(), playlistId?: string) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AddDownloadDialog open onOpenChange={onOpenChange} playlistId={playlistId} />
    </QueryClientProvider>,
  );
  return { onOpenChange };
}

const URL = "https://www.youtube.com/watch?v=aaaaaaaaaaa";

describe("AddDownloadDialog: split a whole album or mix (Phase 35)", () => {
  it("downloads into a playlist and asks for the tracks to take its place", async () => {
    const user = userEvent.setup();
    const { onOpenChange } = renderDialog();
    await user.type(screen.getByRole("textbox", { name: "Video link" }), URL);
    await user.click(screen.getByRole("combobox", { name: /Add to playlist/ }));
    // Only your own manual playlists: smart and synced ones choose their own tracks.
    expect(screen.queryByRole("option", { name: "Recently added" })).toBeNull();
    expect(screen.queryByRole("option", { name: "Synced mix" })).toBeNull();
    expect(screen.queryByRole("option", { name: "Someone else's" })).toBeNull();
    await user.click(screen.getByRole("option", { name: "Road trip" }));

    const split = screen.getByRole("switch", { name: "It’s a whole album or mix: split it into tracks" });
    expect(split).not.toBeChecked();
    expect(screen.queryByRole("switch", { name: "The tracks take its place in the playlist" })).toBeNull();
    await user.click(split);
    const replace = screen.getByRole("switch", { name: "The tracks take its place in the playlist" });
    expect(replace).toBeChecked(); // on by default with a playlist
    await user.click(screen.getByRole("switch", { name: "Every song is by the same artist" }));
    await user.click(screen.getByRole("button", { name: "Add download" }));
    await waitFor(() => expect(download).toHaveBeenCalledWith({ url: URL, playlist_id: "road", split: { replace_in_playlist: true, same_artist: true } }));
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });

  it("opened from a playlist, downloads into that playlist without choosing it again", async () => {
    const user = userEvent.setup();
    renderDialog(vi.fn(), "road");
    expect(screen.getByRole("combobox", { name: /Add to playlist/ })).toHaveTextContent("Road trip");
    await user.type(screen.getByRole("textbox", { name: "Video link" }), URL);
    await user.click(screen.getByRole("switch", { name: "It’s a whole album or mix: split it into tracks" }));
    expect(screen.getByRole("switch", { name: "The tracks take its place in the playlist" })).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Add download" }));
    await waitFor(() => expect(download).toHaveBeenCalledWith({ url: URL, playlist_id: "road", split: { replace_in_playlist: true, same_artist: false } }));
  });

  it("without a playlist there is nothing to replace", async () => {
    const user = userEvent.setup();
    renderDialog();
    await user.type(screen.getByRole("textbox", { name: "Video link" }), URL);
    await user.click(screen.getByRole("switch", { name: "It’s a whole album or mix: split it into tracks" }));
    expect(screen.queryByRole("switch", { name: "The tracks take its place in the playlist" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Add download" }));
    await waitFor(() => expect(download).toHaveBeenCalledWith({ url: URL, playlist_id: null, split: { replace_in_playlist: true, same_artist: false } }));
  });

  it("is a plain download for people who can't import compilations", async () => {
    permissions = ["acquisition.request"];
    const user = userEvent.setup();
    renderDialog();
    expect(screen.queryByTestId("download-split")).toBeNull();
    await user.type(screen.getByRole("textbox", { name: "Video link" }), URL);
    await user.click(screen.getByRole("button", { name: "Add download" }));
    await waitFor(() => expect(download).toHaveBeenCalledWith({ url: URL, playlist_id: null, split: null }));
  });

  it("says so when the compilation importer is turned off", async () => {
    importer = { enabled: false };
    const user = userEvent.setup();
    renderDialog();
    const split = screen.getByRole("switch", { name: "It’s a whole album or mix: split it into tracks" });
    expect(split).toBeDisabled();
    expect(screen.getByTestId("download-split")).toHaveTextContent("Compilation imports are turned off in the server settings.");
    await user.type(screen.getByRole("textbox", { name: "Video link" }), URL);
    await user.click(screen.getByRole("button", { name: "Add download" }));
    await waitFor(() => expect(download).toHaveBeenCalledWith({ url: URL, playlist_id: null, split: null }));
  });
});

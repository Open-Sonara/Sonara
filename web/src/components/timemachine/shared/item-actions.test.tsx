import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render as rtlRender, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { ItemActions } from "./item-actions";
import { tmItem, tmReference } from "./test-fixtures";

let permissions: string[] = ["library.stream", "playlists.create"];
const { play, playlists, toast, push } = vi.hoisted(() => ({
  play: vi.fn(() => true),
  playlists: { create: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
  push: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }), usePathname: () => "/time-machine" }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/library/play", async (original) => ({ ...(await original<typeof import("@/lib/library/play")>()), playTracks: play }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me", permissions } }), useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, playlistsApi: { ...actual.playlistsApi, ...playlists } };
});
vi.mock("@/components/library/track-menu", () => ({ AddToPlaylistSub: () => null, TrackMenuItems: () => null, AddToPlaylistItems: () => null }));
vi.mock("@/components/modules/module-action-items", () => ({ ModuleActionItems: () => null }));

const render = (ui: ReactElement) => rtlRender(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

beforeEach(() => {
  permissions = ["library.stream", "playlists.create"];
  for (const fn of [play, playlists.create, push, ...Object.values(toast)]) fn.mockClear();
  usePlayerStore.setState({ ...initialPlayerData });
});

describe("ItemActions", () => {
  it("plays the playable tracks in the timemachine context and says what's left out", async () => {
    const items = [tmItem(0), tmReference(1), tmItem(2)];
    render(<ItemActions items={items} label="Summer 2019" contextId="mix:1" />);
    expect(screen.getByTestId("timemachine-left-out")).toHaveTextContent("1 recording can’t be played now: it stays in the list and is left out of playback, the queue and playlists.");
    await userEvent.setup().click(screen.getByRole("button", { name: "Shuffle Summer 2019" }));
    expect(play).toHaveBeenCalledWith([items[0].track, items[2].track], 0, { context: { type: "timemachine", id: "mix:1" }, shuffle: true, source: { kind: "time_machine" } });
  });

  it("saves the playable tracks as a new playlist and counts the references left out", async () => {
    const items = [tmItem(0), tmReference(1), tmItem(2), tmReference(3, "not_imported"), tmItem(4, { key: "t:t0", track: tmItem(0).track })];
    playlists.create.mockResolvedValue({ id: "p1", name: "Then" });
    const user = userEvent.setup();
    render(<ItemActions items={items} label="Summer 2019" contextId="mix:1" playlistName="Then" />);
    await user.click(screen.getByTestId("timemachine-save-playlist"));
    expect(await screen.findByTestId("timemachine-save-description")).toHaveTextContent("3 tracks, in this order. 2 recordings that can’t be played now are left out.");
    expect(screen.getByLabelText("Name")).toHaveValue("Then");
    await user.click(screen.getByTestId("timemachine-save-submit"));
    await waitFor(() => expect(playlists.create).toHaveBeenCalledWith({ name: "Then", track_ids: ["t0", "t2", "t0"] }));
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith("Saved “Then” with 3 tracks", expect.objectContaining({ description: "2 recordings that can’t be played now were left out." })),
    );
    expect(screen.queryByTestId("timemachine-save-description")).toBeNull();
  });

  it("saves through the area's own route when it passes one", async () => {
    const onSave = vi.fn().mockResolvedValue({ playlist_id: "p2", name: "Mix", added: 4, left_out: 1 });
    const user = userEvent.setup();
    render(<ItemActions items={[tmItem(0), tmReference(1)]} label="Mix" contextId="mix:2" onSave={onSave} saveNote="Recordings never in your library become empty slots." />);
    await user.click(screen.getByTestId("timemachine-save-playlist"));
    expect(screen.getByTestId("timemachine-save-description")).toHaveTextContent("Recordings never in your library become empty slots.");
    await user.click(screen.getByTestId("timemachine-save-submit"));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith("Mix"));
    expect(playlists.create).not.toHaveBeenCalled();
  });

  it("offers saving only with playlists.create, and nothing to play when nothing can play", () => {
    permissions = ["library.stream"];
    render(<ItemActions items={[tmReference(0), tmReference(1)]} label="Gone" contextId="x" />);
    expect(screen.queryByTestId("timemachine-save-playlist")).toBeNull();
    expect(screen.getByTestId("collection-play")).toBeDisabled();
    expect(screen.getByTestId("timemachine-left-out")).toHaveTextContent("None of these recordings can be played now.");
  });
});

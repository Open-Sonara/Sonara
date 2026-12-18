import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render as rtlRender, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { blendItem, blendReference } from "@/lib/blend/fixtures";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { BlendItemActions } from "./item-actions";

let permissions: string[] = ["library.stream", "playlists.create"];
const { play, toast, push } = vi.hoisted(() => ({ play: vi.fn(() => true), toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() }, push: vi.fn() }));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }), usePathname: () => "/blends/b1/playlist" }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/library/play", async (original) => ({ ...(await original<typeof import("@/lib/library/play")>()), playTracks: play }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me", permissions } }), useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/components/library/track-menu", () => ({ AddToPlaylistSub: () => null, TrackMenuItems: () => null, AddToPlaylistItems: () => null }));
vi.mock("@/components/modules/module-action-items", () => ({ ModuleActionItems: () => null }));

const render = (ui: ReactElement) => rtlRender(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

beforeEach(() => {
  permissions = ["library.stream", "playlists.create"];
  for (const fn of [play, push, ...Object.values(toast)]) fn.mockClear();
  usePlayerStore.setState({ ...initialPlayerData });
});

describe("BlendItemActions", () => {
  it("plays the playable tracks in the Blend's context and says how many are left out", async () => {
    const items = [blendItem(0), blendReference(1), blendItem(2), blendReference(3)];
    render(<BlendItemActions items={items} blendId="b1" label="Road trip" />);
    expect(screen.getByTestId("blend-left-out")).toHaveTextContent("2 tracks can’t be played by you: they stay in the list and are left out of playback, the queue and saved playlists.");
    await userEvent.setup().click(screen.getByRole("button", { name: "Shuffle Road trip" }));
    expect(play).toHaveBeenCalledWith([items[0].track, items[2].track], 0, { context: { type: "blend", id: "b1" }, shuffle: true, source: { kind: "blend" } });
    expect(screen.queryByTestId("blend-save-playlist")).toBeNull(); // only through the area's own route
  });

  it("can't play anything when nothing is playable, and says so", () => {
    render(<BlendItemActions items={[blendReference(0)]} blendId="b1" label="Road trip" />);
    expect(screen.getByRole("button", { name: "Play Road trip" })).toBeDisabled();
    expect(screen.getByTestId("blend-left-out")).toHaveTextContent("You can’t play any of these tracks.");
  });

  it("saves through onSave with what was left out in numbers", async () => {
    const onSave = vi.fn().mockResolvedValue({ playlist_id: "p1", name: "Road trip", added: 2, left_out: 1 });
    const user = userEvent.setup();
    render(<BlendItemActions items={[blendItem(0), blendReference(1), blendItem(2)]} blendId="b1" label="Road trip" onSave={onSave} />);
    await user.click(screen.getByTestId("blend-save-playlist"));
    expect(screen.getByTestId("blend-save-description")).toHaveTextContent("2 tracks, in this order. 1 track you can’t play is left out. It doesn’t change with the Blend.");
    await user.click(screen.getByTestId("blend-save-submit"));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith("Road trip"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Saved “Road trip” with 2 tracks", expect.objectContaining({ description: expect.stringContaining("1 recording") })));
  });

  it("offers no saving without playlists.create", () => {
    permissions = ["library.stream"];
    render(<BlendItemActions items={[blendItem(0)]} blendId="b1" label="Road trip" onSave={vi.fn()} />);
    expect(screen.queryByTestId("blend-save-playlist")).toBeNull();
  });
});

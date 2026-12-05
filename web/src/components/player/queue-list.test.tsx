import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Track } from "@/lib/player/types";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { QueueList } from "./queue-list";

vi.mock("@/components/library/track-menu", () => ({ TrackMenuItems: () => <div>Track actions</div> }));
vi.mock("@/components/modules/slots", () => ({ ModuleSlot: () => null }));
vi.mock("@/lib/api/endpoints", () => ({ tracksApi: { get: vi.fn(() => new Promise(() => {})) } }));

const track = (id: string): Track => ({ id, title: `Song ${id}`, artists: [{ id: "a", name: "Artist" }], album: null, duration_ms: 200_000, artwork_url: null, stream_url: `/s/${id}` });

beforeEach(() => usePlayerStore.setState({ ...initialPlayerData }));

describe("QueueList", () => {
  it("right-clicking an upcoming track offers the queue's actions and the track's", async () => {
    usePlayerStore.getState().setQueue([track("1"), track("2"), track("3")], 0);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <QueueList />
      </QueryClientProvider>,
    );
    fireEvent.contextMenu(screen.getByRole("button", { name: /^Play Song 3/ }));
    const menu = await screen.findByTestId("queue-menu");
    expect(menu).toHaveTextContent("Loading…");
    await userEvent.setup().click(screen.getByRole("menuitem", { name: "Play next" }));
    expect(usePlayerStore.getState().queue.map((e) => e.track.id)).toEqual(["1", "3", "2"]);
    fireEvent.contextMenu(screen.getByRole("button", { name: /^Play Song 2/ }));
    await userEvent.setup().click(await screen.findByRole("menuitem", { name: "Remove from queue" }));
    expect(usePlayerStore.getState().queue.map((e) => e.track.id)).toEqual(["1", "3"]);
  });

  it("Clear queue clears only what's up next: the song playing goes on", async () => {
    usePlayerStore.getState().setQueue([track("1"), track("2"), track("3")], 0);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <QueueList />
      </QueryClientProvider>,
    );
    await userEvent.setup().click(screen.getByRole("button", { name: "Clear queue" }));
    expect(usePlayerStore.getState().queue.map((e) => e.track.id)).toEqual(["1"]);
    expect(usePlayerStore.getState().isPlaying).toBe(true);
    expect(screen.getByText("Nothing queued after this track.")).toBeInTheDocument();
    // With nothing coming up, there's nothing to clear.
    expect(screen.queryByRole("button", { name: "Clear queue" })).toBeNull();
  });
});

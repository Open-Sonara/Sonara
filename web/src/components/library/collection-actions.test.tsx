import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ApiTrack } from "@/lib/api/types";
import type { Track } from "@/lib/player/types";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { CollectionActions } from "./collection-actions";

vi.mock("@/components/modules/module-action-items", () => ({ ModuleActionItems: () => null }));

const track = (id: string): Track => ({ id, title: `Song ${id}`, artists: [{ id: "a", name: "Artist" }], album: null, duration_ms: 200_000, artwork_url: null, stream_url: `/s/${id}` });

function renderActions(onPlay = vi.fn()) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <CollectionActions tracks={[{ id: "t1" } as ApiTrack]} context={{ type: "playlist", id: "p1" }} label="Road trip" onPlay={onPlay} />
    </QueryClientProvider>,
  );
  return onPlay;
}

beforeEach(() => {
  usePlayerStore.setState({ ...initialPlayerData });
});

describe("CollectionActions", () => {
  it("resumes the playlist the queue already holds instead of starting it over", async () => {
    usePlayerStore.getState().setQueue([track("1"), track("2"), track("3")], 1, { context: { type: "playlist", id: "p1" } });
    usePlayerStore.getState().pause();
    usePlayerStore.getState().setProgress(105);
    const onPlay = renderActions();
    const button = screen.getByTestId("collection-play");
    expect(button).toHaveAccessibleName("Resume Road trip");
    await userEvent.setup().click(button);
    expect(onPlay).not.toHaveBeenCalled();
    expect(usePlayerStore.getState()).toMatchObject({ index: 1, currentTime: 105, isPlaying: true });
    expect(button).toHaveAccessibleName("Pause Road trip");
  });

  it("starts another collection from the top", async () => {
    usePlayerStore.getState().setQueue([track("1")], 0, { context: { type: "album", id: "x" } });
    const onPlay = renderActions();
    const button = screen.getByTestId("collection-play");
    expect(button).toHaveAccessibleName("Play Road trip");
    await userEvent.setup().click(button);
    expect(onPlay).toHaveBeenCalledWith(false);
  });
});

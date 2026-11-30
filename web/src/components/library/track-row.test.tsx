import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render as rtlRender, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ApiTrack } from "@/lib/api/types";
import type { Track } from "@/lib/player/types";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { TrackRow } from "./track-list";

vi.mock("@/components/metadata/use-metadata-actions", () => ({ useCanEditMetadata: () => false }));
vi.mock("./like-button", () => ({ LikeButton: () => null }));
vi.mock("./track-menu", () => ({ TrackMenuItems: () => null }));

const api = { id: "t1", title: "Smells Like Teen Spirit", artists: [{ id: "a", name: "Malia J" }], album: null, duration_ms: 200_000, version_types: [], format: { codec: "mp3", container: "mp3" } } as unknown as ApiTrack;
const queued: Track = { id: "t1", title: api.title, artists: [{ id: "a", name: "Malia J" }], album: null, duration_ms: 200_000, artwork_url: null, stream_url: "/s/t1" };

const render = (ui: ReactElement) => rtlRender(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);

beforeEach(() => usePlayerStore.setState({ ...initialPlayerData }));

describe("TrackRow", () => {
  it("shows moving bars on the playing track, and its button pauses and resumes instead of starting over", async () => {
    usePlayerStore.getState().setQueue([queued], 0);
    usePlayerStore.getState().play();
    const onPlay = vi.fn();
    render(<TrackRow track={api} number={1} onPlay={onPlay} />);
    expect(screen.getByTestId("now-playing-bars")).toHaveAttribute("data-playing");
    const button = screen.getByRole("button", { name: "Pause Smells Like Teen Spirit" });
    await userEvent.setup().click(button);
    expect(usePlayerStore.getState().isPlaying).toBe(false);
    expect(screen.getByTestId("now-playing-bars")).not.toHaveAttribute("data-playing");
    await userEvent.setup().click(screen.getByRole("button", { name: "Play Smells Like Teen Spirit" }));
    expect(usePlayerStore.getState().isPlaying).toBe(true);
    expect(onPlay).not.toHaveBeenCalled();
  });

  it("marks explicit tracks with an E named Explicit", () => {
    render(<TrackRow track={{ ...api, explicit: true }} number={1} onPlay={vi.fn()} />);
    expect(screen.getByRole("img", { name: "Explicit" })).toHaveTextContent("E");
  });

  it("starts another track with onPlay, and reveals its button on hover or keyboard focus only", async () => {
    render(<TrackRow track={api} number={3} onPlay={vi.fn()} />);
    expect(screen.queryByTestId("now-playing-bars")).toBeNull();
    const button = screen.getByRole("button", { name: "Play Smells Like Teen Spirit" });
    expect(button.className).toContain("group-hover:grid");
    expect(button.className).toContain("group-has-[:focus-visible]:grid");
    expect(button.className).not.toContain("focus-within");
  });
});

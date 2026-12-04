import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ThemeProvider } from "@/components/layout/theme-provider";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { Track } from "@/lib/player/types";
import { initialPlayerData, selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";
import { FullScreenPlayer } from "./full-screen-player";

vi.mock("next/navigation", () => ({ usePathname: () => "/", useRouter: () => ({ push: vi.fn(), back: vi.fn() }) }));
vi.mock("@/lib/auth/auth-provider", () => ({
  useAuth: () => ({ user: null, preferences: null, applyPreferences: () => undefined }),
  useCurrentUser: () => ({ permissions: [] }),
}));
// The lyrics themselves are covered elsewhere; here only where they sit.
vi.mock("./lyrics-panel", () => ({ LyricsPanel: () => <div data-testid="lyrics-panel">Lyrics</div> }));

const track = (n: number, title = `Song ${n}`): Track => ({
  id: `t${n}`,
  title,
  artists: [{ id: "a1", name: "Kaito" }],
  album: null,
  duration_ms: 200_000,
  artwork_url: null,
  stream_url: `/api/v1/tracks/t${n}/stream`,
});

function renderPlayer() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ThemeProvider>
        <TooltipProvider>
          <FullScreenPlayer />
        </TooltipProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  usePlayerStore.setState({ ...initialPlayerData });
  usePlayerStore.getState().setQueue([track(1), track(2), track(3, "A third song with a title long enough to need truncating on a phone")], 0, { autoplay: false });
  usePlayerStore.getState().setProgress(30, 200);
  useUiStore.setState({ fullScreenPlayerOpen: true });
});

describe("FullScreenPlayer on a phone", () => {
  it("plays, pauses, skips and seeks", async () => {
    renderPlayer();
    const player = screen.getByRole("dialog", { name: "Now playing" });
    const user = userEvent.setup();
    await user.click(within(player).getByRole("button", { name: "Play" }));
    expect(usePlayerStore.getState().isPlaying).toBe(true);
    await user.click(within(player).getByRole("button", { name: "Next" }));
    expect(selectCurrentEntry(usePlayerStore.getState())?.track.title).toBe("Song 2");
    await user.click(within(player).getByRole("button", { name: "Previous" }));
    expect(selectCurrentEntry(usePlayerStore.getState())?.track.title).toBe("Song 1");

    act(() => usePlayerStore.getState().setProgress(30, 200));
    const seek = within(player).getByRole("slider", { name: "Seek" });
    fireEvent.keyDown(seek, { key: "End" });
    expect(usePlayerStore.getState().seekRequest?.time).toBe(200);
  });

  it("keeps the seek bar, previous, play/pause and next under the queue and the lyrics, which take the controls' place", async () => {
    renderPlayer();
    const player = screen.getByRole("dialog", { name: "Now playing" });
    const user = userEvent.setup();
    expect(screen.queryByTestId("fullscreen-mini-controls")).toBeNull();

    await user.click(within(player).getByRole("button", { name: "Queue" }));
    const strip = screen.getByTestId("fullscreen-mini-controls");
    expect(within(strip).getByRole("slider", { name: "Seek" })).toBeInTheDocument();
    await user.click(within(strip).getByRole("button", { name: "Play" }));
    expect(usePlayerStore.getState().isPlaying).toBe(true);
    await user.click(within(strip).getByRole("button", { name: "Next" }));
    expect(selectCurrentEntry(usePlayerStore.getState())?.track.title).toBe("Song 2");

    // A queued track plays from the queue with one tap.
    await user.click(within(player).getByRole("button", { name: /^Play A third song/ }));
    expect(selectCurrentEntry(usePlayerStore.getState())?.track.id).toBe("t3");

    await user.click(within(player).getByTestId("fullscreen-lyrics-toggle"));
    expect(screen.getByTestId("lyrics-panel")).toBeInTheDocument();
    expect(within(screen.getByTestId("fullscreen-mini-controls")).getByRole("button", { name: "Pause" })).toBeInTheDocument();

    await user.click(within(player).getByTestId("fullscreen-lyrics-toggle"));
    expect(screen.queryByTestId("fullscreen-mini-controls")).toBeNull();
  });
});

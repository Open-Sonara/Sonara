import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ThemeProvider } from "@/components/layout/theme-provider";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { Track } from "@/lib/player/types";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { PlayerBar } from "./player-bar";

// The lyrics button can open the full lyrics view (a route).
vi.mock("next/navigation", () => ({ usePathname: () => "/", useRouter: () => ({ push: vi.fn(), back: vi.fn() }) }));

// The sound menu reads saved preferences; none are loaded in this test.
vi.mock("@/lib/auth/auth-provider", () => ({
  useAuth: () => ({ user: null, preferences: null, applyPreferences: () => undefined }),
  useCurrentUser: () => ({ permissions: [] }),
}));

const track: Track = {
  id: "t1",
  title: "Night Drive",
  artists: [{ id: "a1", name: "Kaito" }],
  album: null,
  duration_ms: 200_000,
  artwork_url: null,
  stream_url: "/api/v1/tracks/t1/stream",
};

function renderBar() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <ThemeProvider>
        <TooltipProvider>
          <PlayerBar />
        </TooltipProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  usePlayerStore.setState({ ...initialPlayerData });
});

describe("PlayerBar", () => {
  it("shows an honest empty state with explained, aria-disabled controls", async () => {
    renderBar();
    expect(screen.getByText("Nothing playing")).toBeInTheDocument();
    const play = screen.getByRole("button", { name: "Play" });
    expect(play).toHaveAttribute("aria-disabled", "true");
    expect(play).toHaveAccessibleDescription(/Nothing is playing/);
    expect(screen.getByRole("button", { name: "Previous" })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("button", { name: "Next" })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("button", { name: "Add to Liked Songs" })).toHaveAttribute("aria-disabled", "true");

    await userEvent.click(play);
    expect(usePlayerStore.getState().isPlaying).toBe(false);
  });

  it("enables transport controls once something is queued", async () => {
    renderBar();
    act(() => usePlayerStore.getState().setQueue([track], 0, { autoplay: false }));
    expect(screen.getByText("Night Drive")).toBeInTheDocument();
    const play = screen.getByRole("button", { name: "Play" });
    expect(play).not.toHaveAttribute("aria-disabled");
    await userEvent.click(play);
    expect(usePlayerStore.getState().isPlaying).toBe(true);
    expect(screen.getByRole("button", { name: "Pause" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Repeat: off" }));
    expect(usePlayerStore.getState().repeat).toBe("all");
    expect(screen.getByRole("button", { name: "Repeat: all" })).toHaveAttribute("aria-pressed", "true");
  });
});

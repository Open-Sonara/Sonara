import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { tracksApi } from "@/lib/api/endpoints";
import type { Lyrics } from "@/lib/api/types";
import { seekTimeForLine } from "@/lib/player/lyrics";
import { DEFAULT_LYRICS_PREFS, type LyricsPrefs } from "@/lib/player/lyrics-display";
import { usePlayerStore } from "@/stores/player-store";
import { LyricsPage } from "./lyrics-page";

const prefs = vi.hoisted(() => ({ current: null as LyricsPrefs | null }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ back: vi.fn(), push: vi.fn() }) }));
vi.mock("./use-lyrics-prefs", () => ({ useLyricsPrefs: () => ({ prefs: prefs.current, update: vi.fn(), ready: true }) }));
vi.mock("@/components/settings/lyrics-display-fields", () => ({ LyricsDisplayFields: () => null }));
vi.mock("@/components/connect/use-remote", () => ({
  useDisplayedTrack: () => ({ track: { id: "t1", title: "Night Drive", artists: [{ id: "a1", name: "The Owls" }], artwork_url: null }, remote: null }),
  useRemoteDevice: () => null,
  useRemotePosition: () => 0,
  sendRemoteCommand: vi.fn(),
}));

const lyrics: Lyrics = {
  track_id: "t1",
  status: "found",
  synced: true,
  source: "lrclib",
  language: "en",
  lines: [
    { time_ms: 0, text: "Headlights on the water" },
    { time_ms: 5000, text: "Counting every mile" },
    { time_ms: 10000, text: "Home before the morning" },
  ],
  plain: null,
  lrc: null,
  offset_ms: 0,
  locked: false,
  lookup: "not_needed",
  fetched_at: null,
  next_retry_at: null,
  error: null,
} as Lyrics;

function renderPage() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <LyricsPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
  vi.spyOn(tracksApi, "lyrics").mockResolvedValue(lyrics);
  usePlayerStore.setState({ currentTime: 6 });
});

describe("LyricsPage", () => {
  it("shows synced lines large, marks the current one and seeks on click", async () => {
    prefs.current = { ...DEFAULT_LYRICS_PREFS, size: "xl", align: "center" };
    const seek = vi.fn();
    usePlayerStore.setState({ seek });
    renderPage();
    const current = await screen.findByRole("button", { name: "Counting every mile" });
    expect(current).toHaveAttribute("aria-current", "true");
    expect(current.className).toContain("text-4xl");
    expect(current.className).toContain("text-center");
    expect(screen.getByRole("button", { name: "Headlights on the water" }).className).toContain("opacity-35");
    await userEvent.setup().click(screen.getByRole("button", { name: "Home before the morning" }));
    expect(seek).toHaveBeenCalledWith(seekTimeForLine(lyrics.lines[2]));
  });

  it("uses the listener's own colour with readable text, and leaves past lines undimmed if asked", async () => {
    prefs.current = { ...DEFAULT_LYRICS_PREFS, background: "custom", color: "#f2e6c9", dim_past: false };
    renderPage();
    await screen.findByRole("button", { name: "Counting every mile" });
    const page = screen.getByTestId("lyrics-page");
    expect(page).toHaveAttribute("data-background", "custom");
    expect(page.style.color).toBe("rgb(17, 17, 17)"); // dark text on a pale background
    expect(screen.getByRole("button", { name: "Headlights on the water" }).className).toContain("opacity-60");
  });
});

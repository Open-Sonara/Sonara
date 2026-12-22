import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { queryKeys } from "@/lib/api/query-keys";
import type { RewindCard, RewindReport } from "@/lib/api/types";
import { vizSettingsAnswer } from "@/lib/viz-app/fixtures";
import { PlayAsVisuals } from "./play-as-visuals";

let features: { visualizer?: boolean } | null = { visualizer: true };
const { recap, viz } = vi.hoisted(() => ({
  recap: { start: vi.fn(), scene: vi.fn(), stop: vi.fn() },
  viz: { settings: vi.fn() },
}));

vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }) }));
vi.mock("@/lib/viz-app/rewind-visuals", () => ({
  startRecap: (...args: unknown[]) => {
    recap.start(...args);
    return Promise.resolve({ scene: recap.scene, stop: recap.stop, shown: "Aurora" });
  },
}));
vi.mock("@/lib/viz-app/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/api")>();
  return { ...actual, vizApi: { ...actual.vizApi, ...viz } };
});

const track = (id: string) => ({ id, title: `Song ${id}`, artists: ["Someone"], album: "Album", album_id: "al", artwork_id: `art-${id}`, year: 2020 });
const cards: RewindCard[] = [
  { type: "listening_time", minutes: 5230, hours: 87, previous_minutes: 4000 },
  { type: "top_track", track: track("t1"), plays: 40, runners_up: [] },
];
const report = {
  kind: "year",
  compared_with: null,
  available: true,
  cards,
  personality: null,
  totals: { listening_ms: 1, plays: 1234, completed: 1, skips: 0, tracks: 310, artists: 80, albums: 60, active_days: 200 },
  scope: null,
} as unknown as RewindReport;

function wrap() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(queryKeys.me, { user: { id: "me" }, features });
  return render(
    <QueryClientProvider client={client}>
      <PlayAsVisuals title="2026" report={report} cardReport={report} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  features = { visualizer: true };
  for (const fn of [...Object.values(recap), ...Object.values(viz)]) fn.mockReset();
  viz.settings.mockResolvedValue(vizSettingsAnswer());
});
afterEach(() => vi.useRealTimers());

describe("Play as visuals", () => {
  it("isn't there while the Visualizer is off for the person", () => {
    features = { visualizer: false };
    wrap();
    expect(screen.queryByTestId("rewind-play-visuals")).toBeNull();
  });

  it("shows the cards over the picture, moves on by itself and by the keys, and frees the picture when closed", async () => {
    wrap();
    await userEvent.click(screen.getByTestId("rewind-play-visuals"));
    expect(screen.getByRole("dialog", { name: "2026 as visuals" })).toBeInTheDocument();
    expect(screen.getByTestId("rewind-visuals-card")).toHaveTextContent("2026");
    await waitFor(() => expect(recap.start).toHaveBeenCalledTimes(1));
    expect(recap.start.mock.calls[0][1]).toMatchObject({ reducedMotion: false });
    await waitFor(() => expect(recap.scene).toHaveBeenCalledWith(expect.objectContaining({ colors: { track_id: "t1" } }))); // the opening takes the first cover's colors
    await userEvent.keyboard("{ArrowRight}");
    expect(screen.getByText("Card 2 of 3: Listening time")).toBeInTheDocument();
    await userEvent.keyboard("{ArrowRight}");
    expect(screen.getByText("Card 3 of 3: Top track")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("rewind-visuals-close"));
    await waitFor(() => expect(screen.queryByTestId("rewind-visuals")).toBeNull());
    expect(recap.stop).toHaveBeenCalledTimes(1);
  });

  it("goes on to the next card when one's time is up, and pauses", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    wrap();
    await userEvent.click(screen.getByTestId("rewind-play-visuals"));
    await act(async () => void vi.advanceTimersByTime(5_250));
    expect(screen.getByText("Card 2 of 3: Listening time")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("rewind-visuals-toggle"));
    await act(async () => void vi.advanceTimersByTime(20_000));
    expect(screen.getByText("Card 2 of 3: Listening time")).toBeInTheDocument();
  });
});

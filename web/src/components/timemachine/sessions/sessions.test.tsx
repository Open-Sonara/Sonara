import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { SessionDetail, SessionSummary } from "@/lib/timemachine/sessions";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { tmItem, tmReference } from "../shared/test-fixtures";
import { SessionDetailPage } from "./session-detail";
import { SessionsPage } from "./sessions-page";

let search = new URLSearchParams();
const { router, sessions, play } = vi.hoisted(() => ({
  router: { push: vi.fn(), replace: vi.fn() },
  sessions: { list: vi.fn(), get: vi.fn() },
  play: vi.fn(() => true),
}));
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/time-machine/sessions", useSearchParams: () => search }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] }, preferences: { timezone: "UTC" } }) }));
vi.mock("@/lib/library/play", async (original) => ({ ...(await original<typeof import("@/lib/library/play")>()), playTracks: play }));
vi.mock("@/components/library/like-button", () => ({ LikeButton: () => null }));
vi.mock("@/components/library/track-menu", () => ({ AddToPlaylistSub: () => null, TrackMenuItems: () => null, AddToPlaylistItems: () => null }));
vi.mock("@/components/modules/module-action-items", () => ({ ModuleActionItems: () => null }));
vi.mock("@/lib/timemachine/sessions", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/sessions")>();
  return { ...actual, sessionsApi: sessions };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <TooltipProvider>{node}</TooltipProvider>
    </QueryClientProvider>,
  );
}

const summary = (id: string, day: string, over: Partial<SessionSummary> = {}): SessionSummary => ({
  id,
  day,
  start: `${day}T18:00:00Z`,
  end: `${day}T19:10:00Z`,
  approximate: false,
  approximate_reasons: [],
  events: 6,
  plays: 5,
  listened_ms: 1_200_000,
  unknown_durations: 0,
  recordings: 5,
  sources: [{ key: "native", name: "Played in Sonara" }],
  device_label: "Desk",
  gap_min: 30,
  truncated: false,
  reconstructed: true,
  reason: "Reconstructed from plays close together: no source keeps session ids.",
  ...over,
});

beforeEach(() => {
  search = new URLSearchParams();
  for (const fn of [sessions.list, sessions.get, play, ...Object.values(router)]) fn.mockReset();
  usePlayerStore.setState({ ...initialPlayerData });
});

describe("Sessions", () => {
  it("groups sessions by day and marks approximate times", async () => {
    sessions.list.mockResolvedValue({
      items: [summary("a", "2026-12-12", { approximate: true, approximate_reasons: ["unknown_durations"], unknown_durations: 2 }), summary("b", "2026-12-12"), summary("c", "2026-12-10")],
      next_cursor: null,
      from: "2026-11-14",
      to: "2026-12-13",
      gap_min: 30,
    });
    wrap(<SessionsPage />);
    const rows = await screen.findAllByTestId("session-row");
    expect(rows).toHaveLength(3);
    expect(within(rows[0]).getByRole("link", { name: "About 18:00 – 19:10" })).toHaveAttribute("href", "/time-machine/sessions/a");
    expect(rows[0]).toHaveTextContent("Approximate start and end: some plays don’t say how long they lasted.");
    expect(rows[1]).toHaveTextContent("Played in Sonara on Desk");
    expect(screen.getByTestId("sessions-range")).toHaveTextContent("sessions split after 30 minutes");
    expect(screen.getAllByRole("heading", { level: 3 })).toHaveLength(2);
  });

  it("checks the range and the gap before reading", async () => {
    sessions.list.mockResolvedValue({ items: [], next_cursor: null, from: "2026-11-14", to: "2026-12-13", gap_min: 30 });
    const user = userEvent.setup();
    wrap(<SessionsPage />);
    await screen.findByText("No sessions in these days");
    await user.type(screen.getByTestId("sessions-gap"), "300");
    await user.click(screen.getByTestId("sessions-apply"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enter a whole number from 5 to 240.");
    await user.clear(screen.getByTestId("sessions-gap"));
    await user.type(screen.getByTestId("sessions-gap"), "45");
    await user.click(screen.getByTestId("sessions-apply"));
    expect(router.replace).toHaveBeenCalledWith("/time-machine/sessions?gap=45", { scroll: false });
  });

  it("replays a session in order and continues from a reference's next playable recording", async () => {
    const detail: SessionDetail = { ...summary("a", "2026-12-12"), items: [tmItem(0, { evidence: { played_ms: 61_000 } }), tmReference(1, "file_missing"), tmItem(2)], hidden: 0, skipped: 0, warnings: [] };
    sessions.get.mockResolvedValue(detail);
    const user = userEvent.setup();
    wrap(<SessionDetailPage id="a" />);
    expect(await screen.findByText("Played for 1 min 1 s")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^Play Session on/ }));
    expect(play).toHaveBeenLastCalledWith([detail.items[0].track, detail.items[2].track], 0, expect.objectContaining({ context: { type: "timemachine", id: "session:a" } }));
    await user.click(screen.getByTestId("session-continue"));
    await waitFor(() => expect(play).toHaveBeenLastCalledWith([detail.items[0].track, detail.items[2].track], 1, expect.objectContaining({ context: { type: "timemachine", id: "session:a" } })));
  });
});

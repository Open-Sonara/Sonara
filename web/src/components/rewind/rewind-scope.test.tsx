import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { RewindCard, RewindReport } from "@/lib/api/types";

const ID = "0192f0c4-1111-7222-8333-444455556666";
const { rewindApi, searchApi, push } = vi.hoisted(() => ({
  rewindApi: { report: vi.fn(), regenerate: vi.fn(), playlists: vi.fn() },
  searchApi: { search: vi.fn() },
  push: vi.fn(),
}));
vi.mock("@/lib/api/endpoints", async (original) => ({ ...(await original<object>()), rewindApi, searchApi }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/rewind/2025" }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "u1", display_name: "Zoey", permissions: [] }) }));
vi.mock("@/components/modules/use-extensions", () => ({ useModuleItems: () => [] }));
vi.mock("@/components/timemachine/rewind/historical-rewind-link", () => ({ HistoricalRewindLink: () => null }));
vi.mock("./share-panel", () => ({ SharePanel: ({ report }: { report: RewindReport }) => <div data-testid="share-of">{report.scope?.name ?? "all"}</div> }));
vi.mock("@/components/metadata/genre-picker", () => ({ useGenres: () => ({ data: { items: [{ id: ID, name: "Folk", slug: "folk", parent_id: null }] }, isPending: false }) }));

import { SlideContent } from "./cards";
import { RewindPeriodView } from "./rewind-period";

const track = { id: "t1", title: "Afterglow", artists: ["Nova Lines"], album: null, album_id: null, artwork_id: null, year: 2020 };

function report(over: Partial<RewindReport> = {}): RewindReport {
  return {
    version: 3,
    kind: "year",
    period: { key: "2025", start: null, end: null, first_day: "2025-01-01", last_day: "2025-12-31", days: 365, tz: "Europe/Berlin" },
    totals: { listening_ms: 3_600_000, plays: 20, completed: 18, skips: 1, tracks: 4, artists: 1, albums: 1, active_days: 9 },
    available: true,
    cards: [{ type: "listening_time", minutes: 60, hours: 1, previous_minutes: 30 }],
    personality: null,
    finalized: true,
    stored: true,
    generated_at: "2026-01-02T10:00:00Z",
    scope: null,
    compared_with: { first_day: "2024-01-01", last_day: "2024-12-31", same_part: false },
    counted_before: null,
    ...over,
  };
}

function show(props: Parameters<typeof RewindPeriodView>[0]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <RewindPeriodView {...props} />
    </QueryClientProvider>,
  );
}

const slide = (card: RewindCard) => render(<SlideContent slide={{ kind: "card", card }} report={{ kind: "year", compared_with: null }} />);

beforeEach(() => {
  // Radix's select needs these, which jsdom doesn't have
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.scrollIntoView ??= () => undefined;
  vi.clearAllMocks();
  rewindApi.playlists.mockResolvedValue({ items: [], frozen: true });
  rewindApi.report.mockResolvedValue(report());
  searchApi.search.mockResolvedValue({ artists: [{ id: ID, name: "Nova Lines" }], albums: [], tracks: [] });
});

describe("the Rewind of one artist or genre", () => {
  it("asks for the scope and leaves out what is about all listening", async () => {
    rewindApi.report.mockResolvedValue(report({ scope: { kind: "artist", id: ID, name: "Nova Lines", artwork_id: null } }));
    show({ period: "2025", scope: { kind: "artist", id: ID } });
    expect(await screen.findByRole("heading", { level: 1, name: "Nova Lines, 2025" })).toBeInTheDocument();
    expect(rewindApi.report).toHaveBeenCalledWith("2025", `artist:${ID}`);
    expect(screen.queryByTestId("rewind-playlists")).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Quiz" })).not.toBeInTheDocument();
    expect(screen.getByTestId("share-of")).toHaveTextContent("Nova Lines");
    expect(screen.getByRole("button", { name: /Artist: Nova Lines/ })).toBeInTheDocument();
  });

  it("is chosen on the page of the period", async () => {
    const user = userEvent.setup();
    show({ period: "2025" });
    expect(await screen.findByRole("heading", { level: 1, name: "2025" })).toBeInTheDocument();
    expect(rewindApi.report).toHaveBeenCalledWith("2025", undefined);
    expect(screen.getByRole("link", { name: "Quiz" })).toBeInTheDocument();
    await user.click(screen.getByRole("combobox", { name: "About" }));
    await user.click(await screen.findByRole("option", { name: "One genre" }));
    await user.click(screen.getByRole("button", { name: /^Genre/ }));
    await user.click(await screen.findByRole("option", { name: "Folk" }));
    expect(push).toHaveBeenCalledWith(`/rewind/2025?about=genre:${ID}`);
  });

  it("says that an artist is gone", async () => {
    const { ApiError } = await import("@/lib/api/errors");
    rewindApi.report.mockRejectedValue(new ApiError({ status: 404, code: "not_found", message: "Artist not found." } as never));
    show({ period: "2025", scope: { kind: "artist", id: ID } });
    expect(await screen.findByText("That artist isn’t in the library")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "All your listening" })).toHaveAttribute("href", "/rewind/2025");
  });
});

describe("a saved Rewind", () => {
  it("counted by an older Sonara says so and can be counted again", async () => {
    const user = userEvent.setup();
    rewindApi.report.mockResolvedValue(report({ version: 2, counted_before: "1.15" }));
    rewindApi.regenerate.mockResolvedValue(report());
    show({ period: "2025" });
    const notice = await screen.findByTestId("rewind-counted-before");
    expect(notice).toHaveTextContent("Counted before Sonara 1.15.");
    await user.click(within(notice).getByRole("button", { name: "Count it again" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Regenerate" }));
    await waitFor(() => expect(screen.queryByTestId("rewind-counted-before")).not.toBeInTheDocument());
    expect(rewindApi.regenerate).toHaveBeenCalledWith("2025", undefined);
  });

  it("says which days its changes are against", async () => {
    rewindApi.report.mockResolvedValue(report({ finalized: false, stored: false, compared_with: { first_day: "2024-01-01", last_day: "2024-06-15", same_part: true } }));
    show({ period: "2025" });
    expect(await screen.findByTestId("rewind-compared-with")).toHaveTextContent("Changes are against the same part of the period before");
  });
});

describe("cards", () => {
  it("tell an artist's part, place and first listen", () => {
    const { unmount } = slide({ type: "share_of_listening", name: "Nova Lines", plays: 18, of_plays: 40, share: 0.45, place: 2, among: 3 });
    expect(screen.getByText("45%")).toBeInTheDocument();
    expect(screen.getByText("Number 2 of the 3 artists you played.")).toBeInTheDocument();
    unmount();
    slide({ type: "first_listen", track, date: "2023-06-01", in_period: false });
    expect(screen.getByText(/You first played them on .*2023, as far as Sonara knows\./)).toBeInTheDocument();
  });

  it("show a day without a time, and plays without minutes", () => {
    const { unmount } = slide({ type: "first_track", track, played_at: "2020-01-01T00:00:00Z", date: "2020-01-01", timed: false });
    expect(screen.getByText(/The first thing you played in your year,/)).toHaveTextContent(/2020\.$/);
    expect(screen.getByText(/The first thing you played in your year,/)).not.toHaveTextContent(/2019|\d:\d\d/);
    unmount();
    slide({ type: "busiest_day", date: "2020-01-01", minutes: 0, plays: 12 });
    expect(screen.getByText("12 plays: your busiest day.")).toBeInTheDocument();
  });
});

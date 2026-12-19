import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { HISTORY_DAYS, insightsStatus, insightsVocabulary } from "@/lib/insights/fixtures";
import { answer, answering } from "@/lib/insights/w1/fixtures";
import { pickedOf, selectionOf, withPicked, wordsOf } from "@/lib/insights/w1/history";
import type { HistoryDeletion } from "@/lib/insights/w1/types";
import { expectAccessible, refusal, renderPage } from "@/lib/insights/w1/testing";
import { byDay, HistoryPage, historyText } from "./history-page";

let search = "";
const { api, listening, router, playTracks } = vi.hoisted(() => ({
  api: { status: vi.fn(), vocabulary: vi.fn(), filters: vi.fn(async () => ({ items: [] })) },
  listening: { history: vi.fn(), previewRemoval: vi.fn(), removePlays: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
  playTracks: vi.fn(),
}));
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/insights/history", useSearchParams: () => new URLSearchParams(search) }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "playlists.create"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream", "playlists.create"] } }) }));
vi.mock("@/lib/library/play", async (original) => ({ ...(await original<object>()), playTracks }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/insights/w1/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/w1/api")>();
  return { ...actual, listeningApi: { ...actual.listeningApi, ...listening } };
});

const OUTCOMES = [
  { id: "completed", label: "Heard to the end" },
  { id: "partial", label: "Partly heard" },
  { id: "skipped", label: "Skipped" },
];
const vocabulary = () => {
  const outcome = { ...HISTORY_DAYS.dimensions[0], key: "outcome", label: "How it ended", values: OUTCOMES };
  const field = { key: "outcome", label: "How it ended", kind: "choice" as const, values: OUTCOMES };
  return insightsVocabulary({ datasets: [{ ...HISTORY_DAYS, key: "listening", dimensions: [...HISTORY_DAYS.dimensions, outcome], fields: [...HISTORY_DAYS.fields, { ...HISTORY_DAYS.fields[0], ...field }] }] });
};

const deletion = (more: Partial<HistoryDeletion> = {}): HistoryDeletion => ({
  preview: true,
  events: 1,
  plays: 1,
  listened_ms: 222_000,
  also: [
    { code: "sessions", count: 1, text: "1 listening session" },
    { code: "quizzes", count: 0, text: "0 Rewind quizzes" },
  ],
  stays: [{ code: "likes", count: null, text: "Your likes and playlists stay." }],
  backups: "Recovery points from before still have it.",
  downloaded_files: "Files that were downloaded before can’t be taken back.",
  ...more,
});

beforeEach(() => {
  search = "";
  for (const fn of [...Object.values(api), ...Object.values(listening), ...Object.values(router), playTracks]) fn.mockReset();
  api.filters.mockResolvedValue({ items: [] });
  api.status.mockResolvedValue(insightsStatus({ timezone: "Europe/Berlin", can_create: true }));
  api.vocabulary.mockResolvedValue(vocabulary());
  listening.history.mockImplementation(answering.history as never);
  listening.previewRemoval.mockResolvedValue(deletion());
  listening.removePlays.mockResolvedValue(deletion({ preview: false }));
});

const rows = () => within(screen.getByTestId("history-list")).getAllByTestId("play-row");

describe("the history", () => {
  it("lists every play by day with what is known about it", async () => {
    const { container } = renderPage(<HistoryPage />);
    expect(await screen.findByRole("heading", { name: "What you played, last 30 days" })).toBeInTheDocument();
    expect(screen.getByTestId("history-totals")).toHaveTextContent("20 November to 19 December 2026. 170 starts, 141 of them long enough to count as plays, and 8 h 51 min of listening.");
    expect(screen.getByRole("heading", { name: "Saturday, 19 December 2026" })).toBeInTheDocument();
    expect(rows()).toHaveLength(4);
    expect(rows()[0]).toHaveTextContent("12:56 AMGlass 18.1TessellateLaptop");
    expect(listening.history.mock.calls[0].slice(0, 3)).toEqual([{ period: { preset: "last_30" }, filters: null }, "", null]);
    expect(screen.getByRole("link", { name: "What is known about your plays" })).toHaveAttribute("href", "/insights/settings/data");
    const { from, to } = answer("history").period;
    expect(screen.getByRole("link", { name: "Delete part of your history" })).toHaveAttribute("href", `/settings/privacy?from=${from}&to=${to}#choose-plays`); // the days of this page
    await expectAccessible(container);
  });

  it("says from which day on single plays are kept", async () => {
    listening.history.mockResolvedValue({ ...answer("history"), kept_since: "2026-11-01" });
    const { unmount } = renderPage(<HistoryPage />);
    expect(await screen.findByText("The list begins on 1 November 2026: of older plays only sums are kept. The numbers above count them.")).toBeInTheDocument();
    unmount();
    listening.history.mockResolvedValue({ ...answer("history"), items: [], next_cursor: null, kept_since: "2026-11-01" });
    renderPage(<HistoryPage />);
    expect(await screen.findByText("Only sums are kept of these days")).toBeInTheDocument();
    expect(screen.getByText("Single plays are kept from 1 November 2026 on. What you played before still counts in every number.")).toBeInTheDocument();
  });

  it("plays on from a song", async () => {
    renderPage(<HistoryPage />);
    await screen.findByTestId("history-list");
    await userEvent.click(within(rows()[1]).getByRole("button", { name: "Play Glass 17.1" }));
    const [songs, start, options] = playTracks.mock.calls[0];
    expect(songs.map((t: { id: string }) => t.id)).toEqual(answer("history").items.slice(1).map((p) => p.track_id));
    expect([start, options]).toEqual([0, { source: { kind: "insights" } }]);
  });

  it("looks for words in the address, at most six, once somebody stops typing", async () => {
    renderPage(<HistoryPage />);
    const field = await screen.findByRole("searchbox", { name: "Search your history" });
    await userEvent.type(field, "one two  three four five six seven");
    await waitFor(() => expect(router.replace).toHaveBeenLastCalledWith("/insights/history?q=one+two+three+four+five+six", { scroll: false }));
    expect(router.replace).toHaveBeenCalledTimes(1);
    expect(field).toHaveAccessibleDescription("Only the first 6 words are looked for.");
  });

  it("says what it looked for, and offers no playlist of words", async () => {
    search = "q=glass";
    listening.history.mockResolvedValue({ ...answer("history"), totals: null });
    const { rerender } = renderPage(<HistoryPage />);
    await waitFor(() => expect(screen.getByTestId("history-totals")).toHaveTextContent("Plays with “glass” in the title, the artist or the album."));
    expect(screen.getByRole("searchbox")).toHaveValue("glass");
    expect(listening.history.mock.calls[0][1]).toBe("glass");
    expect(screen.queryByRole("button", { name: "Make a playlist" })).toBeNull();
    expect(screen.getByRole("button", { name: "Save as a file" })).toBeInTheDocument();
    // back, without the words
    search = "";
    rerender(<HistoryPage />);
    await waitFor(() => expect(screen.getByRole("searchbox")).toHaveValue(""));
    expect(screen.getByRole("button", { name: "Make a playlist" })).toBeInTheDocument();
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("filters by how a play ended beside the filter there is", async () => {
    const day = { field: "day", op: "eq", value: "2026-12-18" };
    search = `period=lifetime&filter=${encodeURIComponent(JSON.stringify(day))}`;
    renderPage(<HistoryPage />);
    const how = await screen.findByRole("combobox", { name: "How it ended" });
    await userEvent.click(how);
    await userEvent.click(await screen.findByRole("option", { name: "Skipped" }));
    const to = new URL(router.replace.mock.lastCall![0], "http://x");
    expect(JSON.parse(to.searchParams.get("filter")!)).toEqual({ all: [day, { field: "outcome", op: "eq", value: "skipped" }] });
    expect(to.searchParams.get("period")).toBe("lifetime");
  });

  it("takes the days a data check found something in", async () => {
    const days = { any: ["2026-03-02", "2026-03-04"].map((value) => ({ field: "day", op: "eq", value })) };
    search = `period=lifetime&filter=${encodeURIComponent(JSON.stringify(days))}`;
    renderPage(<HistoryPage />);
    await screen.findByTestId("history-list");
    expect(listening.history.mock.calls.at(-1)![0]).toEqual({ period: { preset: "lifetime" }, filters: days });
  });

  it("offers a way on when nothing matches", async () => {
    search = "q=zzz&period=yesterday";
    listening.history.mockResolvedValue({ ...answer("history"), items: [], totals: null, next_cursor: null, tracks: {} });
    renderPage(<HistoryPage />);
    expect(await screen.findByText("No play in these days has “zzz” in its title, artist or album.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Remove the words" }));
    expect(router.replace).toHaveBeenLastCalledWith("/insights/history?period=yesterday", { scroll: false });
  });

  it("loads older plays a page at a time", async () => {
    const older = answer("history");
    older.items = older.items.map((p, i) => ({ ...p, id: `old-${i}`, day: "2026-12-01" }));
    listening.history.mockImplementation(async (_ask, _q, cursor) => (cursor ? { ...older, totals: null, next_cursor: null } : answer("history")));
    renderPage(<HistoryPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Show more plays" }));
    await waitFor(() => expect(rows()).toHaveLength(8));
    expect(listening.history.mock.calls.at(-1)![2]).toBe(answer("history").next_cursor);
    expect(screen.getByRole("heading", { name: "Tuesday, 1 December 2026" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show more plays" })).toBeNull();
  });
});

describe("removing a play", () => {
  const ask = async (index = 0) => {
    const row = rows()[index];
    await userEvent.click(within(row).getByRole("button", { name: /^Details of/ }));
    await userEvent.click(within(row).getByTestId("play-remove"));
    return screen.findByTestId("remove-play");
  };

  it("asks with what would go, takes exactly that, and moves the focus to the next play", async () => {
    renderPage(<HistoryPage />);
    await screen.findByTestId("history-list");
    const [play] = answer("history").items;
    const dialog = await ask();
    expect(dialog).toHaveTextContent("Glass 18.1 by Tessellate, Saturday, 19 December 2026, 12:56 AM. This can’t be undone.");
    expect(await within(dialog).findByText("1 listening session")).toBeInTheDocument();
    expect(dialog).toHaveTextContent("Recovery points from before still have it.");
    expect(dialog).toHaveTextContent("Files that were downloaded before can’t be taken back.");
    expect(dialog).not.toHaveTextContent("quizzes"); // nothing of it goes
    const chosen = { recordings: [play.key], since: play.started_at, until: "2026-12-18T23:56:33.138Z" };
    expect(listening.previewRemoval.mock.calls[0][0]).toEqual(chosen);
    listening.history.mockResolvedValue({ ...answer("history"), items: answer("history").items.slice(1) });
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove the play" }));
    expect(listening.removePlays).toHaveBeenCalledWith(chosen, 1);
    await waitFor(() => expect(screen.queryByTestId("remove-play")).toBeNull());
    expect(rows()).toHaveLength(3);
    await waitFor(() => expect(rows()[0]).toHaveFocus());
    expect(rows()[0]).toHaveTextContent("Glass 17.1");
  });

  it("goes back to the button when the play is kept", async () => {
    renderPage(<HistoryPage />);
    await screen.findByTestId("history-list");
    const dialog = await ask(1);
    await userEvent.click(await within(dialog).findByRole("button", { name: "Keep it" }));
    await waitFor(() => expect(within(rows()[1]).getByTestId("play-remove")).toHaveFocus());
    expect(listening.removePlays).not.toHaveBeenCalled();
  });

  it("asks again when more would go by now, and says when one day has several", async () => {
    listening.removePlays.mockRejectedValueOnce(refusal(409, "conflict", { reason: "changed" }));
    renderPage(<HistoryPage />);
    await screen.findByTestId("history-list");
    const dialog = await ask();
    listening.previewRemoval.mockResolvedValue(deletion({ events: 2 }));
    await userEvent.click(await within(dialog).findByRole("button", { name: "Remove the play" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Your history has changed since. Look at what would go now.");
    expect(await within(dialog).findByText(/Your history has 2 plays of this recording at that moment\. All of them go\./)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove 2 plays" }));
    expect(listening.removePlays).toHaveBeenLastCalledWith(expect.anything(), 2);
  });

  it("tells Sonara Vault's refusal in its own words", async () => {
    listening.removePlays.mockRejectedValueOnce(refusal(409, "protection_blocked"));
    renderPage(<HistoryPage />);
    await screen.findByTestId("history-list");
    const dialog = await ask();
    await userEvent.click(await within(dialog).findByRole("button", { name: "Remove the play" }));
    expect(await within(dialog).findByRole("alert")).not.toHaveTextContent("Your history has changed since");
    expect(listening.previewRemoval).toHaveBeenCalledTimes(1);
  });
});

describe("the page's own parts of its address", () => {
  const skipped = { field: "outcome", op: "eq" as const, value: "skipped" };
  const day = { field: "day", op: "eq" as const, value: "2026-12-18" };

  it("reads and changes one field of a filter, and leaves the others", () => {
    expect(pickedOf(null, "outcome")).toBeNull();
    expect(pickedOf({ all: [day, skipped] }, "outcome")).toBe("skipped");
    expect(pickedOf({ field: "outcome", op: "in", value: ["skipped", "partial"] }, "outcome")).toBe("several");
    expect(withPicked(day, "outcome", "skipped")).toEqual({ all: [day, skipped] });
    expect(withPicked({ all: [day, skipped] }, "outcome", null)).toEqual(day);
    expect(withPicked(skipped, "outcome", null)).toBeNull();
    // what is nested belongs to the filter as a whole
    const nested = { any: [skipped, day] };
    expect(pickedOf(nested, "outcome")).toBeNull();
    expect(withPicked(nested, "outcome", "partial")).toEqual({ all: [nested, { ...skipped, value: "partial" }] });
  });

  it("looks for at most six words", () => {
    expect(wordsOf("  a b ")).toEqual({ text: "a b", left: 0 });
    expect(wordsOf("a b c d e f g h")).toEqual({ text: "a b c d e f", left: 2 });
    expect(wordsOf("   ")).toEqual({ text: "", left: 0 });
  });

  it("names one play by its recording and its moment, or its day", () => {
    const play = { key: "x:1", started_at: "2019-12-31T23:59:59.999Z", day: "2020-01-01", time_precision: "minute" };
    expect(selectionOf(play)).toEqual({ recordings: ["x:1"], since: "2019-12-31T23:59:59.999Z", until: "2020-01-01T00:00:00.000Z" });
    expect(selectionOf({ ...play, time_precision: "day" })).toEqual({ recordings: ["x:1"], first_day: "2020-01-01", last_day: "2020-01-01" });
  });

  it("groups by day, and counts in words", () => {
    const items = answer("history").items.map((p, i) => ({ ...p, day: i < 3 ? "2026-12-19" : "2026-12-18" }));
    expect(byDay(items).map((d) => [d.day, d.from, d.plays.length])).toEqual([["2026-12-19", 0, 3], ["2026-12-18", 3, 1]]);
    expect(historyText({ starts: 1, plays: 1, listened_ms: 60_000 })).toBe("1 play, and 1 min of listening.");
    expect(historyText({ starts: 3, plays: 1, listened_ms: 0 })).toBe("3 starts, 1 of them long enough to count as a play.");
  });
});

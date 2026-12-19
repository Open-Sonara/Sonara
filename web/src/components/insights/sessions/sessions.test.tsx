import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { HISTORY_DAYS, insightsStatus, insightsVocabulary } from "@/lib/insights/fixtures";
import { answer, answering } from "@/lib/insights/w1/fixtures";
import { expectAccessible, refusal, renderPage } from "@/lib/insights/w1/testing";
import { CompareSessionsPage } from "./compare-sessions-page";
import { SessionPage } from "./session-page";
import { SessionsPage } from "./sessions-page";

let search = "";
const { api, listening, router, playTracks, playlists, who } = vi.hoisted(() => ({
  api: { status: vi.fn(), vocabulary: vi.fn(), filters: vi.fn(async () => ({ items: [] })) },
  listening: { sessions: vi.fn(), session: vi.fn(), compareSessions: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
  playTracks: vi.fn(),
  playlists: { create: vi.fn() },
  who: { permissions: ["library.stream", "playlists.create"] },
}));
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/insights/listening/sessions", useSearchParams: () => new URLSearchParams(search) }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: who.permissions }), useAuth: () => ({ user: { id: "me", permissions: who.permissions } }) }));
vi.mock("@/lib/library/play", async (original) => ({ ...(await original<object>()), playTracks }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/insights/w1/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/w1/api")>();
  return { ...actual, listeningApi: { ...actual.listeningApi, ...listening } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, playlistsApi: { ...actual.playlistsApi, ...playlists } };
});

const ids = answer("sessions").items.map((s) => s.id);

beforeEach(() => {
  search = "";
  who.permissions = ["library.stream", "playlists.create"];
  for (const fn of [...Object.values(api), ...Object.values(listening), ...Object.values(router), playTracks, playlists.create]) fn.mockReset();
  api.filters.mockResolvedValue({ items: [] });
  api.status.mockResolvedValue(insightsStatus({ timezone: "Europe/Berlin" }));
  api.vocabulary.mockResolvedValue(insightsVocabulary({ datasets: [{ ...HISTORY_DAYS, key: "listening" }] }));
  for (const [name, fn] of Object.entries(listening)) fn.mockImplementation(answering[name as keyof typeof answering] as never);
});

describe("sessions", () => {
  it("lists them with what they were, and the break that ends one", async () => {
    const { container } = renderPage(<SessionsPage />);
    const list = await screen.findByTestId("session-list");
    expect(within(list).getAllByRole("listitem")).toHaveLength(4);
    expect(screen.getByText(/more than 30 minutes, which you can change in Insights’ settings/)).toBeInTheDocument();
    expect(screen.getByText(/29 sessions, 19 min on average, the longest 43 min\. 141 plays and 8 h 50 min of music in them\./)).toBeInTheDocument();
    const first = within(list).getByRole("link", { name: "Tuesday, 15 December 2026, 8:04 AM to 8:41 AM" });
    expect(first).toHaveAttribute("href", `/insights/listening/sessions/${ids[0]}`);
    await expectAccessible(container);
  });

  it("doesn't open or compare a session whose single plays aren't kept", async () => {
    const [first, ...others] = answer("sessions").items;
    listening.sessions.mockResolvedValue({ ...answer("sessions"), items: [{ ...first, summarized: true, artists: [], genres: [], different_artists: null, different_genres: null }, ...others] });
    const { unmount } = renderPage(<SessionsPage />);
    const [row] = within(await screen.findByTestId("session-list")).getAllByRole("listitem");
    expect(row).toHaveTextContent("Tuesday, 15 December 2026, 8:04 AM to 8:41 AM");
    expect(row).toHaveTextContent("only sums kept");
    expect(screen.getByText(/^“Only sums kept”: the single plays of these sessions aren’t kept any more/)).toBeInTheDocument();
    expect(within(row).queryByRole("link")).toBeNull();
    expect(within(row).queryByRole("checkbox")).toBeNull();
    unmount();
    listening.session.mockRejectedValue(new ApiError({ status: 404, code: "not_found", message: "Not found.", details: { reason: "summarized" } }));
    renderPage(<SessionPage id={ids[0]} />);
    expect(await screen.findByText("This session can’t be opened any more")).toBeInTheDocument();
  });

  it("puts two to four side by side", async () => {
    search = `chosen=${ids[0]}&period=last_30`;
    const { rerender } = renderPage(<SessionsPage />);
    expect(await screen.findByText("1 session chosen. Choose another one to compare them.")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Compare them" })).toBeNull();
    await userEvent.click(screen.getAllByRole("checkbox")[1]);
    expect(router.replace).toHaveBeenLastCalledWith(`/insights/listening/sessions?chosen=${ids[0]}%2C${ids[1]}&period=last_30`, { scroll: false });
    search = `chosen=${ids.join(",")}&period=last_30`;
    rerender(<SessionsPage />);
    expect(await screen.findByRole("link", { name: "Compare them" })).toHaveAttribute("href", `/insights/listening/sessions/compare?ids=${ids.join(",")}&period=last_30`);
    expect(screen.getByText("4 sessions chosen, as many as can be compared.")).toBeInTheDocument();
  });

  it("loads more, and can try again when that fails", async () => {
    const more = { ...answer("sessions"), totals: null, next_cursor: null, items: answer("sessions").items.map((s, i) => ({ ...s, id: `${i}`.repeat(8) })) };
    listening.sessions.mockImplementation(async (_ask, _order, cursor) => {
      if (!cursor) return answer("sessions");
      throw refusal(500, "internal_error");
    });
    renderPage(<SessionsPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Show more sessions" }));
    expect(await screen.findByRole("alert", {}, { timeout: 5000 })).toBeInTheDocument();
    expect(within(screen.getByTestId("session-list")).getAllByRole("listitem")).toHaveLength(4);
    listening.sessions.mockImplementation(async (_ask, _order, cursor) => (cursor ? more : answer("sessions")));
    await userEvent.click(screen.getByRole("button", { name: "Show more sessions" }));
    await waitFor(() => expect(within(screen.getByTestId("session-list")).getAllByRole("listitem")).toHaveLength(8));
    expect(screen.queryByRole("button", { name: "Show more sessions" })).toBeNull();
  });

  it("offers a way on when there are none", async () => {
    search = "period=yesterday";
    listening.sessions.mockResolvedValue({ ...answer("sessions"), items: [], next_cursor: null });
    renderPage(<SessionsPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Show all time" }));
    expect(router.replace).toHaveBeenLastCalledWith("/insights/listening/sessions?period=lifetime", { scroll: false });
  });
});

describe("one session", () => {
  it("shows its songs in time, what was repeated and how they ended", async () => {
    const { container } = renderPage(<SessionPage id={ids[0]} />);
    expect(await screen.findByRole("heading", { name: "Session on Tuesday, 15 December 2026" })).toBeInTheDocument();
    expect(screen.getByTestId("session-figures")).toHaveTextContent("Plays11 (12 started)Different songs11");
    expect(screen.getByTestId("session-outcomes")).toHaveTextContent("9 heard to the end, 2 partly heard, 1 skipped.");
    expect(screen.getByTestId("session-repeated")).toHaveTextContent("2 plays");
    expect(screen.getByTestId("session-timeline")).toHaveTextContent("Higher is more energetic, estimated from the sound. Known for 8 of 11 plays.");
    expect(within(screen.getByTestId("session-plays")).getAllByTestId("play-row")).toHaveLength(5);
    await expectAccessible(container);
  });

  it("plays it again in its order, and keeps it as a playlist", async () => {
    playlists.create.mockResolvedValue({ id: "p1", name: "Evening" });
    renderPage(<SessionPage id={ids[0]} />);
    await userEvent.click(await screen.findByTestId("session-play"));
    const played = playTracks.mock.calls[0];
    const order = answer("session").track_ids;
    expect(played[0].map((t: { id: string }) => t.id)).toEqual(order);
    expect(played.slice(1)).toEqual([0, { source: { kind: "insights" } }]);
    await userEvent.click(screen.getByTestId("session-save"));
    const dialog = await screen.findByRole("dialog");
    const name = within(dialog).getByRole("textbox");
    expect(name).toHaveValue("Session on Tuesday, 15 December 2026");
    await userEvent.clear(name);
    await userEvent.type(name, "Evening{Enter}");
    await waitFor(() => expect(playlists.create).toHaveBeenCalledWith({ name: "Evening", track_ids: order }));
  });

  it("says when its songs aren't in the library, and who may not save doesn't see the button", async () => {
    who.permissions = ["library.stream"];
    const data = answer("session");
    const { rerender } = renderPage(<SessionPage id={ids[0]} />);
    await screen.findByTestId("session-play");
    expect(screen.queryByTestId("session-save")).toBeNull();
    listening.session.mockResolvedValue({ ...data, tracks: {}, track_ids: [] });
    rerender(<SessionPage id={ids[1]} />);
    expect(await screen.findByText(/None of these songs are in your library/)).toBeInTheDocument();
    expect(screen.queryByTestId("session-play")).toBeNull();
  });

  it("leads to deleting its plays, also when none of its songs are in the library", async () => {
    const data = answer("session");
    const { rerender } = renderPage(<SessionPage id={ids[0]} />);
    const href = `/settings/privacy?session=${data.session.id}#choose-plays`;
    expect(await screen.findByRole("link", { name: "Delete this session…" })).toHaveAttribute("href", href);
    listening.session.mockResolvedValue({ ...data, tracks: {}, track_ids: [] });
    rerender(<SessionPage id={ids[1]} />);
    await screen.findByText(/None of these songs are in your library/);
    expect(screen.getByRole("link", { name: "Delete this session…" })).toHaveAttribute("href", href);
  });

  it("doesn't invent an energy nobody measured", async () => {
    const data = answer("session");
    for (const p of data.energy.points) p.energy = null;
    Object.assign(data.energy, { mean: null, change: null, trend: null });
    listening.session.mockResolvedValue(data);
    renderPage(<SessionPage id={ids[0]} />);
    expect(await screen.findByTestId("session-timeline")).toHaveTextContent("None of these songs were analysed, so their energy isn’t known.");
  });

  it("tells what was recorded about a play, and what wasn't", async () => {
    renderPage(<SessionPage id={ids[0]} />);
    const [first] = within(await screen.findByTestId("session-plays")).getAllByTestId("play-row");
    const details = within(first).getByRole("button", { name: "Details of Morning 16.1, 8:04 AM" });
    await userEvent.click(details);
    expect(details).toHaveAttribute("aria-expanded", "true");
    const list = within(first).getByTestId("play-details");
    expect(list).toHaveTextContent("AlbumNot recorded");
    expect(list).toHaveTextContent("Device or appPhone");
    expect(list).toHaveTextContent("Recorded bySonara");
  });

  it("says when a session isn't there any more", async () => {
    listening.session.mockRejectedValue(refusal(404, "not_found"));
    renderPage(<SessionPage id={ids[0]} />);
    expect(await screen.findByText("This session isn’t there any more")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "All sessions" })).toBeInTheDocument();
  });
});

describe("sessions side by side", () => {
  it("compares what they had, and names what was in all of them", async () => {
    search = `ids=${ids[0]},${ids[1]}&period=last_30`;
    const { container } = renderPage(<CompareSessionsPage />);
    const table = await screen.findByTestId("session-table");
    expect(within(table).getAllByRole("columnheader")).toHaveLength(2);
    expect(within(table).getByRole("row", { name: /^Plays 11 \(12 started\)/ })).toBeInTheDocument();
    expect(within(table).getByRole("rowheader", { name: "Energy" })).toBeInTheDocument();
    expect(screen.getByTestId("sessions-common")).toBeInTheDocument();
    expect(listening.compareSessions.mock.calls[0][0]).toEqual([ids[0], ids[1]]);
    await expectAccessible(container);
  });

  it("asks for nothing with fewer than two", async () => {
    search = `ids=${ids[0]},not-an-id`;
    renderPage(<CompareSessionsPage />);
    expect(await screen.findByTestId("sessions-compare")).toBeInTheDocument();
    expect(listening.compareSessions).not.toHaveBeenCalled();
  });
});

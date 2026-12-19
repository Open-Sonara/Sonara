import { onlineManager, useQueryClient } from "@tanstack/react-query";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { insightsResult, insightsStatus, insightsVocabulary, metricColumn } from "@/lib/insights/fixtures";
import { useInsightsQuery } from "@/lib/insights/use-insights";
import { listeningKeys } from "@/lib/insights/w1/api";
import { answer } from "@/lib/insights/w1/fixtures";
import { usePage } from "@/lib/insights/w1/use-page";
import { expectAccessible, refusal, renderPage } from "@/lib/insights/w1/testing";
import { formatDateTime } from "@/lib/utils/format";
import { useOfflineStore } from "@/stores/offline-store";
import { InsightsCenterShell } from "../center-shell";
import { Answered } from "../listening/common";
import { fromText } from "./answers-from";
import { LastNumbers } from "./last-numbers";

const { api } = vi.hoisted(() => ({ api: { status: vi.fn(), vocabulary: vi.fn(), query: vi.fn(), filters: vi.fn(async () => ({ items: [] })) } }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/insights/listening", useSearchParams: () => new URLSearchParams() }));
const user = { id: "me", permissions: ["library.stream"] };
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => user, useAuth: () => ({ user }), useMeQuery: () => ({ data: undefined }) }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});

const THEN = "2026-12-17T10:00:00Z";
const load = vi.fn();
function Numbers({ of = "last_30" }: { of?: string }) {
  const page = usePage(listeningKeys.part("test", of), load as () => Promise<{ plays: number; computed_at: string }>);
  return (
    <Answered answer={page} title="your numbers">
      {(data) => <p>{data.plays} plays</p>}
    </Answered>
  );
}
function Asked() {
  const { state, error } = useInsightsQuery({ dataset: "listening", metrics: ["plays"], period: { preset: "last_30" } });
  return (
    <p>
      {state}: {(error as Error | null)?.message}
    </p>
  );
}
/** Asks again, as new plays make the pages do. */
function Refresh() {
  const client = useQueryClient();
  return <button onClick={() => void client.invalidateQueries({ queryKey: ["insights", "numbers"] })}>Refresh</button>;
}
const shell = (node: ReactNode) => (
  <InsightsCenterShell>
    {node}
    <Refresh />
  </InsightsCenterShell>
);

/** The connection goes, as the browser tells the app and its queries. */
const connection = (on: boolean) =>
  act(async () => {
    onlineManager.setOnline(on);
    useOfflineStore.getState().set({ online: on });
  });

beforeEach(() => {
  for (const fn of [...Object.values(api), load]) fn.mockReset();
  api.filters.mockResolvedValue({ items: [] });
  api.status.mockResolvedValue(insightsStatus());
  api.vocabulary.mockResolvedValue(insightsVocabulary());
  api.query.mockResolvedValue(insightsResult({ columns: [metricColumn("plays", "Plays")], rows: [] }));
  load.mockResolvedValue({ plays: 12, computed_at: THEN });
});
afterEach(async () => connection(true));

describe("without a connection", () => {
  it("keeps the numbers on the page and says from when they are", async () => {
    const { container } = renderPage(shell(<Numbers />));
    expect(await screen.findByText("12 plays")).toBeInTheDocument();
    expect(screen.queryByTestId("insights-from")).not.toBeInTheDocument();
    await connection(false);
    expect(await screen.findByTestId("insights-from")).toHaveTextContent(`You’re offline. These numbers are from ${formatDateTime(THEN)}.`);
    expect(screen.getByText("12 plays")).toBeInTheDocument();
    expect(within(screen.getByTestId("insights-from")).queryByRole("button")).not.toBeInTheDocument(); // there's nothing to try
    await expectAccessible(container);
    await connection(true);
    await waitFor(() => expect(screen.queryByTestId("insights-from")).not.toBeInTheDocument());
  });

  it("doesn't show one period's numbers for another, nor waits for ever", async () => {
    const view = renderPage(shell(<Numbers />));
    expect(await screen.findByText("12 plays")).toBeInTheDocument();
    await connection(false);
    view.rerender(shell(<Numbers of="year" />));
    expect(await screen.findByText("This wasn’t opened on this device before, so it needs a connection.")).toBeInTheDocument();
    expect(screen.queryByText("12 plays")).not.toBeInTheDocument();
    expect(screen.getByTestId("insights-from")).toHaveTextContent("You’re offline. What wasn’t opened on this device before needs a connection.");
    load.mockResolvedValue({ plays: 400, computed_at: THEN });
    await connection(true);
    expect(await screen.findByText("400 plays")).toBeInTheDocument();
  });

  it("says the same of a single question", async () => {
    const view = renderPage(shell(<p>Nothing asked</p>));
    await screen.findByText("Nothing asked");
    await connection(false);
    view.rerender(shell(<Asked />));
    expect(await screen.findByText("error: This wasn’t opened on this device before, so it needs a connection.")).toBeInTheDocument();
  });

  it("leads nowhere but says why when Insights was never opened here", async () => {
    await connection(false);
    renderPage(shell(<Numbers />));
    expect(await screen.findByText("Insights needs a connection")).toBeInTheDocument();
    expect(load).not.toHaveBeenCalled();
  });
});

describe("when newer numbers can't be had", () => {
  it("shows the ones from before with their time, until trying again works", async () => {
    renderPage(shell(<Numbers />));
    expect(await screen.findByText("12 plays")).toBeInTheDocument();
    load.mockRejectedValue(refusal(422, "invalid"));
    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
    const from = await screen.findByTestId("insights-from");
    expect(from).toHaveTextContent(`Newer numbers couldn’t be loaded. These numbers are from ${formatDateTime(THEN)}.`);
    expect(screen.getByText("12 plays")).toBeInTheDocument();
    load.mockResolvedValue({ plays: 13, computed_at: THEN });
    await userEvent.click(within(from).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("13 plays")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId("insights-from")).not.toBeInTheDocument());
  });

  it("leaves a part that never came to its own message", async () => {
    load.mockRejectedValue(refusal(422, "invalid"));
    renderPage(shell(<Numbers />));
    expect(await screen.findByText("Couldn’t load your numbers")).toBeInTheDocument();
    expect(screen.queryByTestId("insights-from")).not.toBeInTheDocument();
  });

  it("tells some of a page's numbers from all of them", () => {
    const at = Date.parse(THEN);
    expect(fromText({ at, some: true })).toBe(`Some of these numbers are from ${formatDateTime(THEN)}.`);
    expect(fromText({ at: null, some: false })).toBeNull();
  });
});

describe("opening Sonara without a connection", () => {
  it("has the last numbers to read, with their time", async () => {
    const { container } = renderPage(<LastNumbers answers={{ at: Date.parse(THEN), overview: answer("overview"), artists: answer("ranking_artists"), tracks: null }} />);
    const section = within(screen.getByRole("region", { name: "Your listening, as last seen" }));
    expect(section.getByText(new RegExp(`These numbers are from ${formatDateTime(THEN)}; what you played since isn’t in them.`))).toBeInTheDocument();
    expect(section.getByText("Listening time").nextSibling).toHaveTextContent(/\d+ h/);
    expect(within(section.getByRole("region", { name: "Artists you played most" })).getAllByRole("listitem").length).toBeGreaterThan(2);
    expect(section.queryByText("Tracks you played most")).not.toBeInTheDocument();
    expect(section.queryByRole("link")).not.toBeInTheDocument(); // nothing here can be opened now
    await expectAccessible(container);
  });
});

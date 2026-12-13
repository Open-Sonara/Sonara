import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Era, EraList } from "@/lib/timemachine/eras";
import type { TimeMachineJob } from "@/lib/timemachine/types";
import { ErasPage } from "./eras-page";

const { eras, tm, nav } = vi.hoisted(() => ({
  eras: { list: vi.fn(), analyze: vi.fn(), analysis: vi.fn(), update: vi.fn(), remove: vi.fn(), create: vi.fn(), merge: vi.fn(), split: vi.fn(), get: vi.fn() },
  tm: { job: vi.fn(), resolve: vi.fn() },
  nav: { search: new URLSearchParams() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/time-machine/eras", useSearchParams: () => nav.search }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] }, features: {} }) }));
vi.mock("@/lib/timemachine/eras", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/eras")>();
  return { ...actual, erasApi: { ...actual.erasApi, ...eras } };
});
vi.mock("@/lib/timemachine/api", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/api")>();
  return { ...actual, timeMachineApi: { ...actual.timeMachineApi, ...tm } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

function era(id: string, over: Partial<Era> = {}): Era {
  return {
    id,
    spec: `era:${id}`,
    title: `Era ${id}`,
    description: null,
    start_day: "2018-01-01",
    end_day: "2018-12-31",
    days: 365,
    origin: "detected",
    status: "proposed",
    user_edited: false,
    signals: {},
    analysis_id: "a1",
    algorithm_version: 1,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...over,
  };
}

function job(over: Partial<TimeMachineJob> = {}): TimeMachineJob {
  return {
    id: "j1",
    kind: "era_analysis",
    status: "queued",
    origin: "user",
    step: null,
    waiting_for: null,
    progress: {},
    params: {},
    result: {},
    error: null,
    attempts: 0,
    next_attempt_at: null,
    cancel_requested: false,
    created_at: "2026-12-13T10:00:00Z",
    started_at: null,
    finished_at: null,
    ...over,
  };
}

const list = (items: Era[], over: Partial<EraList> = {}): EraList => ({
  items,
  counts: { proposed: items.filter((e) => e.status === "proposed").length, accepted: items.filter((e) => e.status === "accepted").length, hidden: 0 },
  window: "quarter",
  analysis: null,
  job: null,
  ...over,
});

beforeEach(() => {
  for (const fn of [...Object.values(eras), ...Object.values(tm)]) fn.mockReset();
  nav.search = new URLSearchParams();
  Element.prototype.scrollIntoView ??= () => undefined;
});

describe("a link from the Timeline", () => {
  it("marks the eras that overlap the period it names", async () => {
    nav.search = new URLSearchParams("period=year:2018");
    tm.resolve.mockResolvedValue({ items: [{ spec: "year:2018", kind: "year", start_day: "2018-01-01", end_day: "2018-12-31", days: 365, label: "2018", precision: "year", partial: false, partial_reasons: [], subject_id: null, coverage: { state: "sufficient" } }] });
    eras.list.mockResolvedValue(list([era("e1"), era("e2", { title: "Later", start_day: "2020-01-01", end_day: "2020-12-31" })]));
    wrap(<ErasPage />);
    expect(await screen.findByTestId("timemachine-eras-period")).toHaveTextContent(/^1 era overlaps 2018 \(/);
    const rows = screen.getAllByTestId("timemachine-era-row");
    expect(rows.find((r) => r.textContent?.includes("Era e1"))).toHaveAttribute("data-covers", "true");
    expect(rows.find((r) => r.textContent?.includes("Later"))).not.toHaveAttribute("data-covers");
    expect(tm.resolve).toHaveBeenCalledWith("year:2018");
  });
});

describe("ErasPage", () => {
  it("starts the analysis and follows it", async () => {
    eras.list.mockResolvedValue(list([]));
    eras.analyze.mockResolvedValue({ job: job() });
    tm.job.mockResolvedValue(job({ status: "running", step: "reading", progress: { windows: 3, total: 10 } }));
    wrap(<ErasPage />);
    expect(await screen.findByText("No eras yet")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Find my eras" }));
    const progress = await screen.findByTestId("timemachine-era-progress");
    await waitFor(() => expect(progress).toHaveTextContent("Reading 3 of 10 quarters"));
    expect(within(progress).getByRole("progressbar", { name: "Analysis progress" })).toBeInTheDocument();
    expect(screen.getByTestId("timemachine-era-analyze")).toBeDisabled();
    expect(tm.job).toHaveBeenCalledWith("j1");
  });

  it("lists eras with what their names rest on, keeps one and offers to merge two", async () => {
    const basis = { title_basis: { signal: "genres", key: "synthwave", label: "Synthwave", share: 0.46 } };
    eras.list.mockResolvedValue(
      list([era("b", { start_day: "2019-01-01", end_day: "2019-12-31", title: "Synthwave era", signals: basis }), era("a", { status: "accepted", origin: "user", title: "University" })], {
        analysis: { id: "a1", created_at: "2026-12-01T10:00:00Z", params: {}, algorithm_version: 1, data_version: 3, stale: true, first_day: "2018-01-01", last_day: "2019-12-31", windows_total: 8, qualifying: 7, eras: 2, new: 1, updated: 0, removed: 0, kept: 1, origin: "user" },
      }),
    );
    eras.update.mockImplementation(async (id: string, changes: object) => ({ ...era(id), title: "Synthwave era", ...changes }));
    wrap(<ErasPage />);
    const rows = await screen.findAllByTestId("timemachine-era-row");
    expect(rows.map((r) => within(r).getByRole("link").textContent)).toEqual(["University", "Synthwave era"]);
    expect(rows[0]).toHaveTextContent("Named by you");
    expect(rows[1]).toHaveTextContent("Named after its top genre: 46% of plays with a known value.");
    expect(screen.getByTestId("timemachine-era-analysis")).toHaveTextContent("8 windows of your history in quarters, 7 with enough listening, 2 eras found (1 new)");
    expect(screen.getByText(/Your listening history changed since then/)).toBeInTheDocument();
    expect(screen.getByTestId("timemachine-era-strip")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Keep Synthwave era" }));
    await waitFor(() => expect(eras.update).toHaveBeenCalledWith("b", { status: "accepted" }));

    expect(screen.queryByTestId("timemachine-era-merge")).toBeNull();
    fireEvent.click(screen.getByRole("checkbox", { name: "Select University to merge" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Synthwave era to merge" }));
    expect(screen.getByTestId("timemachine-era-merge")).toHaveTextContent("Merge 2 eras");
  });
});

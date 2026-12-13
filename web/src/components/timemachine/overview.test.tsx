import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { CoverageBlock, Overview } from "@/lib/timemachine/types";
import { TimeMachineOverview } from "./overview";
import { TimeMachineShell } from "./time-machine-shell";

let permissions = ["library.stream"];
const { tm, workspace } = vi.hoisted(() => ({
  tm: { overview: vi.fn(), savePreferences: vi.fn(), rebuild: vi.fn() },
  workspace: { addItem: vi.fn(), pin: vi.fn(), unpin: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/time-machine" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/timemachine/api", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/api")>();
  return { ...actual, timeMachineApi: { ...actual.timeMachineApi, ...tm } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, workspaceApi: { ...actual.workspaceApi, ...workspace } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const counts = { events: 120, plays: 100, listened_ms: 125 * 60_000, unknown_duration: 4, day_precision: 0, minute_precision: 0, unmatched: 2 };
const coverage = (over: Partial<CoverageBlock> = {}): CoverageBlock => ({
  pending: false,
  status: "ready",
  first_day: "2019-04-02",
  last_day: "2026-12-10",
  counts,
  gaps: [],
  warnings: [{ code: "unknown_durations", message: "Some plays have no known length." }],
  aggregate_only: { plays: 0, recordings: 0, sources: [] },
  sources: [
    { key: "native", kind: "native", name: "Played in Sonara", adapter: null, included: true, first_day: "2024-01-01", last_day: "2026-12-10", ...counts, plays: 60 },
    { key: "s1", kind: "imported", name: "Last.fm", adapter: "lastfm", included: false, first_day: "2019-04-02", last_day: "2023-12-31", ...counts, plays: 40 },
  ],
  ...over,
});
const view = (blocks: Overview["blocks"], over: Partial<Overview> = {}): Overview => ({ today: "2026-12-13", tz: "UTC", data_version: 3, status: "ready", pinned: false, blocks, ...over });

describe("Time Machine overview", () => {
  beforeEach(() => {
    permissions = ["library.stream"];
    for (const fn of [...Object.values(tm), ...Object.values(workspace)]) fn.mockReset();
  });

  it("shows coverage, sources, years and jobs from the server's blocks", async () => {
    tm.overview.mockResolvedValue(
      view([
        { name: "coverage", data: coverage() },
        { name: "periods", data: { first_day: "2019-04-02", last_day: "2026-12-10", pending: false, years: [{ year: 2026, spec: "year:2026", plays: 60 }, { year: 2019, spec: "year:2019", plays: 40 }], presets: [] } },
        { name: "jobs", data: { active: [{ job_id: "j", kind: "aggregate", status: "running", step: null, waiting_for: null, progress: { months: 7 }, error: null }] } },
      ]),
    );
    wrap(<TimeMachineOverview />);
    const panel = await screen.findByTestId("timemachine-coverage");
    expect(within(panel).getByTestId("timemachine-coverage-counts")).toHaveTextContent("100");
    expect(within(panel).getByText("2 h 5 min")).toBeInTheDocument();
    expect(within(panel).getByText("Left out by your settings")).toBeInTheDocument();
    expect(within(panel).getByText("Some plays have no known length.")).toBeInTheDocument();
    expect(within(panel).queryByTestId("timemachine-rebuild")).toBeNull(); // a count is running
    expect(screen.getByTestId("timemachine-years")).toHaveTextContent("2026 · 60 plays");
    expect(screen.getByTestId("timemachine-jobs")).toHaveTextContent("Running · 7 months counted");
    // each job is a list item (its progress a status inside it), so the list holds only list items
    const jobs = within(screen.getByTestId("timemachine-jobs"));
    expect(jobs.getByRole("listitem")).toContainElement(jobs.getByRole("status"));
  });

  it("says the history is being counted instead of showing zeros", async () => {
    tm.overview.mockResolvedValue(view([{ name: "coverage", data: coverage({ pending: true, counts: null, status: "building", warnings: [] }) }]));
    wrap(<TimeMachineOverview />);
    expect(await screen.findByTestId("timemachine-coverage-pending")).toBeInTheDocument();
    expect(screen.queryByTestId("timemachine-coverage-counts")).toBeNull();
    expect(screen.queryByText("40 plays")).toBeNull();
    expect(screen.queryByTestId("timemachine-years")).toBeNull();
  });

  it("starts a new count and pins Time Machine to the sidebar", async () => {
    tm.overview.mockResolvedValue(view([{ name: "coverage", data: coverage() }, { name: "jobs", data: { active: [] } }]));
    tm.rebuild.mockResolvedValue({ job: { id: "j" } });
    workspace.addItem.mockResolvedValue(undefined);
    workspace.pin.mockResolvedValue(undefined);
    const user = userEvent.setup();
    wrap(<TimeMachineOverview />);
    await user.click(await screen.findByTestId("timemachine-rebuild"));
    await waitFor(() => expect(tm.rebuild).toHaveBeenCalled());
    await user.click(screen.getByTestId("timemachine-pin"));
    await waitFor(() => expect(workspace.pin).toHaveBeenCalledWith("page:time-machine"));
    expect(workspace.addItem).toHaveBeenCalledWith("page:time-machine");
  });

  it("offers to turn Time Machine on when the person turned it off", async () => {
    tm.overview.mockRejectedValue(new ApiError({ status: 409, code: "timemachine_disabled", message: "off", details: { reason: "person" } }));
    tm.savePreferences.mockResolvedValue({ enabled: true });
    const user = userEvent.setup();
    wrap(<TimeMachineOverview />);
    await user.click(await screen.findByTestId("timemachine-turn-on"));
    await waitFor(() => expect(tm.savePreferences).toHaveBeenCalledWith({ enabled: true }));
  });

  it("says when the server turned it off", async () => {
    tm.overview.mockRejectedValue(new ApiError({ status: 409, code: "timemachine_disabled", message: "off", details: { reason: "server" } }));
    wrap(<TimeMachineOverview />);
    expect(await screen.findByText("Time Machine is turned off on this server")).toBeInTheDocument();
    expect(screen.queryByTestId("timemachine-turn-on")).toBeNull();
  });

  it("shows nothing to look back on without history", async () => {
    tm.overview.mockResolvedValue(view([{ name: "coverage", data: coverage({ first_day: null, last_day: null, sources: [], counts: null, pending: true }) }]));
    wrap(<TimeMachineOverview />);
    expect(await screen.findByText("Nothing to look back on yet")).toBeInTheDocument();
  });
});

describe("Time Machine shell", () => {
  it("lists built sections and refuses people without library.stream", () => {
    wrap(
      <TimeMachineShell>
        <p>page</p>
      </TimeMachineShell>,
    );
    const nav = screen.getByRole("navigation", { name: "Time Machine" });
    expect(within(nav).getAllByRole("link", { name: "Overview" })[0]).toHaveAttribute("aria-current", "page");
    expect(within(nav).getAllByRole("link", { name: "Timeline" })[0]).toHaveAttribute("href", "/time-machine/timeline");
    permissions = ["library.view"];
    wrap(
      <TimeMachineShell>
        <p>hidden</p>
      </TimeMachineShell>,
    );
    expect(screen.getByText("Time Machine isn’t available for your account")).toBeInTheDocument();
    expect(screen.queryByText("hidden")).toBeNull();
  });
});

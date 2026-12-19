import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { dimensionColumn, insightsJob, insightsPreferences, insightsResult, insightsStatus, insightsVocabulary, methodology, metricColumn, row, span } from "@/lib/insights/fixtures";
import { visibleInsightsPages } from "@/lib/insights/nav";
import type { InsightsQuery } from "@/lib/insights/types";
import { WORKSPACE_KEY } from "@/lib/workspace/use-workspace";
import { InsightsCenterShell } from "./center-shell";
import { DefinitionList, explainedBy } from "./methodology";
import { InsightsOverview } from "./overview";
import { changeText } from "./parts";
import { StatsOrInsights } from "./stats-redirect";

let permissions = ["library.stream"];
let pathname = "/insights";
let search = "";
let guest: object | null = null;
const { api, router, workspace } = vi.hoisted(() => ({
  api: { filters: vi.fn(async () => ({ items: [] })), status: vi.fn(), vocabulary: vi.fn(), methodology: vi.fn(), query: vi.fn(), queue: vi.fn(), job: vi.fn(), jobResult: vi.fn(), preferences: vi.fn(), savePreferences: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
  workspace: { workspace: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => pathname, useSearchParams: () => new URLSearchParams(search) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/auth/use-demo", () => ({ useGuestDemo: () => guest }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, workspaceApi: { ...actual.workspaceApi, ...workspace } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  return { client, ...render(<QueryClientProvider client={client}>{node}</QueryClientProvider>) };
}
const page = () =>
  wrap(
    <InsightsCenterShell>
      <InsightsOverview />
    </InsightsCenterShell>,
  );

const refusal = (status: number, code: string, details: Record<string, unknown> = {}) => new ApiError({ status, code, message: "No.", details });
const COLUMNS = [metricColumn("listened_ms", "Listening time", { unit: "ms" }), metricColumn("plays", "Plays"), metricColumn("active_days", "Active days", { unit: "days" }), metricColumn("average_per_active_day", "Average per active day", { unit: "ms" })];
const HOUR = 3_600_000;

/** Answers the overview's two questions: the totals, and the table by its step of time. */
function answers(totals = insightsResult({ columns: COLUMNS, totals: { listened_ms: 12 * HOUR, plays: 180, active_days: 1, average_per_active_day: null } })) {
  api.query.mockImplementation(async (query: InsightsQuery) => {
    const step = query.dimensions?.[0];
    if (!step) return totals;
    return insightsResult({ columns: [dimensionColumn(step, step === "day" ? "Day" : "Month", { type: "time" }), ...COLUMNS.slice(0, 3)], rows: [row({ [step]: ["2026-12-18", "Dec 18, 2026"] }, { listened_ms: HOUR, plays: 15, active_days: 1 }), row({ [step]: ["2026-12-17", "Dec 17, 2026"] }, { listened_ms: 0, plays: 0, active_days: 0 })] });
  });
}

beforeEach(() => {
  // jsdom has neither of them, and Radix' select asks for both
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.scrollIntoView ??= () => {};
  permissions = ["library.stream"];
  pathname = "/insights";
  search = "";
  guest = null;
  for (const fn of [...Object.values(api), ...Object.values(router), ...Object.values(workspace)]) fn.mockReset();
  api.status.mockResolvedValue(insightsStatus());
  api.vocabulary.mockResolvedValue(insightsVocabulary());
  api.methodology.mockResolvedValue(methodology());
  api.savePreferences.mockResolvedValue(insightsPreferences());
  workspace.workspace.mockResolvedValue({ insights: true });
  answers();
});

describe("the center", () => {
  it("lists only pages that work, and links keep the period", async () => {
    search = "period=year&filter=%7B%22field%22%3A%22weekday%22%2C%22op%22%3A%22in%22%2C%22value%22%3A%5B%226%22%5D%7D";
    page();
    expect(screen.getByRole("heading", { level: 1, name: "Insights" })).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Insights" });
    const names = within(nav).getAllByRole("link").map((l) => l.textContent);
    // Which pages are on is their builders' business; pages for other permissions are never among them
    expect(new Set(names)).toEqual(new Set(Object.values(visibleInsightsPages({ id: "me", permissions } as never)).flat().map((p) => p.label)));
    expect(names).toEqual(expect.arrayContaining(["Overview", "Settings"]));
    expect(names).not.toContain("Storage");
    expect(within(nav).getAllByRole("link", { name: "Overview" })[0]).toHaveAttribute("href", "/insights?period=year");
    expect(within(nav).getAllByRole("link", { name: "Overview" })[0]).toHaveAttribute("aria-current", "page");
    await screen.findByTestId("insights-overview");
  });

  it("shows nothing to people who can't play music", () => {
    permissions = ["library.view"];
    page();
    expect(screen.getByText("Insights isn’t available for your account")).toBeInTheDocument();
    expect(api.status).not.toHaveBeenCalled();
  });

  it("gives the overview's place to Statistics while Insights is off", async () => {
    search = "period=year:2025";
    api.status.mockRejectedValue(refusal(409, "insights_disabled", { reason: "person" }));
    const { client } = page();
    client.setQueryData(WORKSPACE_KEY, { insights: true });
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/stats?period=2025"));
    expect(client.getQueryData(WORKSPACE_KEY)).toMatchObject({ insights: false });
    expect(api.status).toHaveBeenCalledTimes(1); // a refusal isn't asked again
    expect(screen.queryByTestId("insights-how")).toBeNull();
  });

  it("says that it's off on the other pages, and turns it on for you", async () => {
    pathname = "/insights/tracks";
    api.status.mockRejectedValue(refusal(409, "insights_disabled", { reason: "person" }));
    wrap(<InsightsCenterShell>tracks</InsightsCenterShell>);
    expect(await screen.findByText("You turned Insights off")).toBeInTheDocument();
    expect(screen.queryByText("tracks")).toBeNull();
    api.status.mockResolvedValue(insightsStatus());
    await userEvent.click(screen.getByTestId("insights-turn-on"));
    expect(api.savePreferences).toHaveBeenCalledWith({ enabled: true });
    expect(await screen.findByText("tracks")).toBeInTheDocument();
  });

  it("can't be turned on by you when it's off for the server", async () => {
    pathname = "/insights/tracks";
    api.status.mockRejectedValue(refusal(409, "insights_disabled", { reason: "server" }));
    wrap(<InsightsCenterShell>tracks</InsightsCenterShell>);
    expect(await screen.findByText("Insights is turned off on this server")).toBeInTheDocument();
    expect(screen.queryByTestId("insights-turn-on")).toBeNull();
    expect(screen.getByRole("link", { name: "Open Statistics" })).toHaveAttribute("href", "/stats");
  });

  it("still opens its settings while it's off", async () => {
    pathname = "/insights/settings";
    api.status.mockRejectedValue(refusal(409, "insights_disabled", { reason: "server" }));
    wrap(<InsightsCenterShell>the switch</InsightsCenterShell>);
    expect(screen.getByText("the switch")).toBeInTheDocument();
  });

  it("says which permission a page needs", async () => {
    pathname = "/insights/storage";
    wrap(<InsightsCenterShell>bytes</InsightsCenterShell>);
    expect(await screen.findByText("You can’t open this page")).toBeInTheDocument();
    expect(screen.queryByText("bytes")).toBeNull();
  });

  it("saves the browser's time zone once, and only when none was chosen", async () => {
    api.status.mockResolvedValue(insightsStatus({ timezone: "UTC", timezone_chosen: false }));
    page();
    await waitFor(() => expect(api.savePreferences).toHaveBeenCalledWith({ timezone: Intl.DateTimeFormat().resolvedOptions().timeZone }));
    await waitFor(() => expect(api.status).toHaveBeenCalledTimes(2)); // everything is counted in the new zone
    expect(api.savePreferences).toHaveBeenCalledTimes(1);
  });

  it("leaves a chosen zone and a demo account's alone", async () => {
    const first = page();
    await screen.findByTestId("insights-overview");
    first.unmount();
    guest = {};
    api.status.mockResolvedValue(insightsStatus({ timezone_chosen: false }));
    page();
    await screen.findByTestId("insights-overview");
    expect(api.savePreferences).not.toHaveBeenCalled();
  });

  it("explains every number, at the one that was asked about", async () => {
    page();
    await userEvent.click(await screen.findByRole("button", { name: "How “Plays” is calculated" }));
    const drawer = await screen.findByTestId("insights-methodology");
    expect(await within(drawer).findByText("Starts that were heard for at least 30 seconds.")).toBeInTheDocument();
    expect(within(drawer).getByTestId("definition-plays")).toHaveFocus();
    expect(within(drawer).queryByRole("heading", { name: "Library" })).toBeNull(); // no definitions in it
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.getByRole("button", { name: "How “Plays” is calculated" })).toHaveFocus());
  });

  it("explains the numbers without a definition too, and finds them by their words", async () => {
    const storage = { ...insightsVocabulary().datasets[0], key: "storage", label: "Storage", metrics: [{ key: "bytes", label: "Stored", unit: "bytes", additive: true, basis: "measured" as const, definition: null, description: "Everything Sonara stores." }] };
    api.vocabulary.mockResolvedValue(insightsVocabulary({ datasets: [...insightsVocabulary().datasets, storage] }));
    api.methodology.mockResolvedValue(methodology({ bases: [{ id: "estimated", label: "Estimated", description: "Worked out from something related." }] }));
    page();
    await userEvent.click(await screen.findByTestId("insights-how"));
    const drawer = await screen.findByTestId("insights-methodology");
    expect(drawer).toHaveFocus(); // not the search field
    expect(await within(drawer).findByText("Worked out from something related.")).toBeInTheDocument();
    const own = within(drawer).getByTestId("own-measures").querySelector("details")!;
    expect(own).not.toHaveAttribute("open");
    await userEvent.type(within(drawer).getByRole("searchbox", { name: "Find a word or a number" }), "sonara STORES");
    expect(within(drawer).getByTestId("definition-storage.bytes")).toHaveTextContent("Everything Sonara stores.");
    expect(within(drawer).getByTestId("own-measures").querySelector("details")).toHaveAttribute("open");
    expect(within(drawer).queryByTestId("definition-plays")).toBeNull();
    await userEvent.type(within(drawer).getByRole("searchbox"), " zzz");
    expect(within(drawer).getByRole("status")).toHaveTextContent("Nothing here has these words.");
  });

  it("opens at a number that only its own data explains", async () => {
    const storage = { ...insightsVocabulary().datasets[0], key: "storage", label: "Storage", metrics: [{ key: "completed", label: "Completed", unit: "count", additive: true, basis: "measured" as const, definition: null, description: "Files that arrived." }] };
    const { rerender } = render(<DefinitionList data={methodology()} datasets={[storage]} term={explainedBy("storage", storage.metrics[0])} />);
    expect(screen.getByTestId("definition-storage.completed")).toHaveFocus();
    rerender(<DefinitionList data={methodology()} datasets={[storage]} term={explainedBy("storage", { key: "plays", definition: "plays" })} />);
    expect(screen.getByTestId("definition-plays")).toHaveFocus();
  });
});

describe("the overview", () => {
  it("shows the numbers of the period in the address, and a table", async () => {
    page();
    expect(await screen.findByTestId("insights-total-listened_ms")).toHaveTextContent("12 h");
    expect(screen.getByTestId("insights-total-active_days")).toHaveTextContent("1 day");
    expect(screen.getByTestId("insights-total-average_per_active_day")).toHaveTextContent("Not known"); // never 0
    const table = await screen.findByRole("table");
    expect(within(table).getByRole("row", { name: "Dec 18, 2026 1 h 15" })).toBeInTheDocument();
    expect(within(table).getByRole("row", { name: "Dec 17, 2026 0 min 0" })).toBeInTheDocument();
    expect(api.query.mock.calls[0][0]).toEqual({ dataset: "history_days", metrics: ["listened_ms", "plays", "active_days", "average_per_active_day"], period: { preset: "last_30" }, compare: null, filters: null });
    expect(api.query.mock.calls[1][0]).toMatchObject({ dimensions: ["day"], sort: [{ by: "day", direction: "desc" }] });
    expect(screen.getByRole("link", { name: "Statistics page" })).toHaveAttribute("href", "/stats?period=30d");
  });

  it("splits a long period into months, and compares", async () => {
    search = "period=year&compare=previous";
    const then = { period: span({ from: "2025-01-01", to: "2025-12-18", end: "2025-12-31", days: 352, label: "2025", kind: "year" }), enough_data: true, same_part: true };
    answers(
      insightsResult({
        columns: COLUMNS,
        period: span({ from: "2026-01-01", end: "2026-12-31", days: 352, label: "This year", kind: "year", running: true }),
        comparison: then,
        totals: { listened_ms: { value: 3 * HOUR, previous: 2 * HOUR, change: HOUR, percent: 50 }, plays: { value: 40, previous: 60, change: -20, percent: -33.3 }, active_days: { value: 4, previous: 4, change: 0, percent: 0 }, average_per_active_day: { value: HOUR, previous: null } },
        coverage: [{ key: "listened_ms", known: 38, total: 40, of: "starts", since: null }],
        warnings: [{ code: "day_not_over", message: "Today isn't over yet." }],
      }),
    );
    page();
    expect(await screen.findByTestId("insights-total-listened_ms")).toHaveTextContent("50 % more(2 h before)");
    expect(screen.getByTestId("insights-total-plays")).toHaveTextContent("33 % less(60 before)");
    expect(screen.getByTestId("insights-total-active_days")).toHaveTextContent("The same as before");
    expect(screen.getByTestId("insights-compared")).toHaveTextContent("This year compared with 2025: the first 352 days of each, because this period isn’t over.");
    expect(screen.getByTestId("insights-notes")).toHaveTextContent("Today isn't over yet.Listening time is known for 38 of 40 starts.");
    expect(await screen.findByRole("heading", { name: "By month" })).toBeInTheDocument();
    expect(await screen.findByRole("columnheader", { name: "Active days" })).toBeInTheDocument();
  });

  it("starts with the period you prefer", async () => {
    api.status.mockResolvedValue(insightsStatus({ default_period: "lifetime" }));
    search = "compare=previous";
    page();
    await screen.findByTestId("insights-total-plays");
    expect(api.query.mock.calls[0][0]).toMatchObject({ period: { preset: "lifetime" }, compare: null }); // all time has nothing before it
    expect(screen.getByRole("combobox", { name: "Compare with" })).toBeDisabled();
  });

  it("says when nothing was ever played, and why", async () => {
    api.status.mockResolvedValue(insightsStatus({ recording: false, history: { first_day: null, last_day: null, counted_through: null, counting: false } }));
    page();
    expect(await screen.findByText("Nothing played yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open privacy settings" })).toHaveAttribute("href", "/settings/privacy");
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("says that plays aren't recorded while there are older ones", async () => {
    api.status.mockResolvedValue(insightsStatus({ recording: false }));
    page();
    expect(await screen.findByTestId("insights-recording-off")).toBeInTheDocument();
    expect(await screen.findByTestId("insights-total-plays")).toBeInTheDocument();
  });

  it("has a job count what takes too long", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const answered = insightsResult({ columns: COLUMNS, totals: { listened_ms: HOUR, plays: 77, active_days: 3, average_per_active_day: HOUR } });
    api.query.mockRejectedValue(refusal(422, "query_too_heavy", { reason: "timeout", can_queue: true }));
    api.queue.mockResolvedValue({ job: insightsJob() });
    api.job.mockResolvedValueOnce(insightsJob({ status: "running" })).mockResolvedValue(insightsJob({ status: "completed", has_result: true }));
    api.jobResult.mockResolvedValue(answered);
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Count in the background" }), { advanceTimers: vi.advanceTimersByTime });
    expect(await screen.findByTestId("insights-counting")).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(4000));
    expect(await screen.findByTestId("insights-total-plays")).toHaveTextContent("77");
    expect(api.queue).toHaveBeenCalledTimes(1);
    vi.useRealTimers();
  });

  it("shows an error with a way to try again", async () => {
    api.query.mockRejectedValueOnce(refusal(422, "validation_failed"));
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId("insights-total-plays")).toHaveTextContent("180");
  });
});

describe("the period and the filter", () => {
  it("are kept in the address", async () => {
    search = "period=last_7&tab=x";
    page();
    await screen.findByTestId("insights-total-plays");
    await userEvent.click(screen.getByRole("combobox", { name: "Period" }));
    expect(screen.getByRole("option", { name: "2024" })).toBeInTheDocument(); // the year of the first play
    expect(screen.queryByRole("option", { name: "2023" })).toBeNull();
    await userEvent.click(screen.getByRole("option", { name: "2025" }));
    expect(router.replace).toHaveBeenLastCalledWith("/insights?period=year%3A2025&tab=x", { scroll: false });
    await userEvent.click(screen.getByRole("combobox", { name: "Compare with" }));
    await userEvent.click(screen.getByRole("option", { name: "A year earlier" }));
    expect(router.replace).toHaveBeenLastCalledWith("/insights?period=last_7&tab=x&compare=year_before", { scroll: false });
  });

  it("can be days you choose", async () => {
    page();
    await screen.findByTestId("insights-total-plays");
    await userEvent.click(screen.getByRole("combobox", { name: "Period" }));
    await userEvent.click(screen.getByRole("option", { name: "Choose dates…" }));
    const dialog = await screen.findByRole("dialog", { name: "Choose dates" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Show these days" }));
    expect(within(dialog).getByText("Choose the first day.")).toBeInTheDocument();
    await userEvent.type(within(dialog).getByLabelText("First day"), "2026-12-01");
    await userEvent.click(within(dialog).getByRole("button", { name: "Show these days" }));
    expect(router.replace).toHaveBeenLastCalledWith("/insights?from=2026-12-01&to=2026-12-18", { scroll: false });
  });

  it("adds a filter from the values a field has, and takes it out again", async () => {
    page();
    await screen.findByTestId("insights-total-plays");
    await userEvent.click(await screen.findByTestId("insights-add-filter"));
    const dialog = await screen.findByRole("dialog", { name: "Filter" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Filter by something" }));
    await userEvent.click(within(dialog).getByRole("combobox", { name: "What" }));
    await userEvent.click(await screen.findByRole("option", { name: "Weekday" }));
    await userEvent.click(within(dialog).getByTestId("filter-values"));
    await userEvent.click(await screen.findByRole("option", { name: "Saturday" }));
    await userEvent.keyboard("{Escape}");
    await userEvent.click(within(dialog).getByRole("button", { name: "Use this filter" }));
    const [address] = router.replace.mock.calls.at(-1) as [string];
    expect(JSON.parse(new URLSearchParams(address.split("?")[1]).get("filter") as string)).toEqual({ field: "weekday", op: "eq", value: "6" });
  });

  it("uses what this page's data knows of it, and says what it doesn't", async () => {
    search = `filter=${encodeURIComponent(JSON.stringify({ all: [{ field: "weekday", op: "in", value: ["6", "7"] }, { field: "codec", op: "eq", value: "flac" }] }))}`;
    page();
    await screen.findByTestId("insights-total-plays");
    expect(api.query.mock.calls[0][0]).toMatchObject({ filters: { field: "weekday", op: "in", value: ["6", "7"] } });
    const chips = screen.getByTestId("insights-filters");
    expect(chips).toHaveTextContent("Weekday is Saturday or Sunday");
    expect(chips).toHaveTextContent("A filter this page can’t use");
    await userEvent.click(within(chips).getByRole("button", { name: "Remove: Weekday is Saturday or Sunday" }));
    const [address] = router.replace.mock.calls.at(-1) as [string];
    expect(new URLSearchParams(address.split("?")[1]).get("filter")).toContain("codec");
  });
});

describe("a change since the earlier period", () => {
  const minutes = (ms: number) => `${ms / 60_000} min`;
  it("is said without making anything up", () => {
    expect(changeText({ value: 5 }, String)).toBeNull();
    expect(changeText({ value: 5, previous: null }, String)).toBe("Not known before");
    expect(changeText({ value: 5, previous: 0, change: 5, percent: null, new: true }, String)).toBe("Nothing before");
    expect(changeText({ value: 120_000, previous: 60_000, change: 60_000, percent: null }, minutes)).toBe("1 min more"); // too few plays for a percentage
    expect(changeText({ value: 999, previous: 1000, change: -1, percent: -0.1 }, String)).toBe("Less than 1 % less");
  });
});

describe("the Statistics page", () => {
  const stats = (overview: boolean) => wrap(<StatsOrInsights overview={overview}>statistics</StatsOrInsights>);

  it("stays until the full overview is there", () => {
    stats(false);
    expect(screen.getByText("statistics")).toBeInTheDocument();
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("then goes to Insights with its period, unless Insights is off", async () => {
    search = "period=90d";
    const first = stats(true);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/insights?period=last_90"));
    expect(screen.queryByText("statistics")).toBeNull();
    first.unmount();
    router.replace.mockReset();
    workspace.workspace.mockResolvedValue({ insights: false });
    stats(true);
    expect(await screen.findByText("statistics")).toBeInTheDocument();
    expect(router.replace).not.toHaveBeenCalled();
  });
});

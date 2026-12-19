import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { HISTORY_DAYS, insightsPreferences, insightsResult, insightsStatus, insightsVocabulary, methodology } from "@/lib/insights/fixtures";
import { visibleInsightsPages } from "@/lib/insights/nav";
import { answering } from "@/lib/insights/w1/fixtures";
import { WORKSPACE_KEY } from "@/lib/workspace/use-workspace";
import { InsightsCenterShell } from "./center-shell";
import { DefinitionList, explainedBy } from "./methodology";
import { InsightsOverview } from "./overview/overview";
import { changeText } from "./parts";
import { StatsOrInsights } from "./stats-redirect";

let permissions = ["library.stream"];
let pathname = "/insights";
let search = "";
let guest: object | null = null;
const { api, listening, router, workspace } = vi.hoisted(() => ({
  listening: { overview: vi.fn(), ranking: vi.fn(), heatmap: vi.fn(), history: vi.fn(), newArtists: vi.fn(), diversity: vi.fn(), songVersions: vi.fn() },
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
vi.mock("@/lib/insights/w1/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/w1/api")>();
  return { ...actual, listeningApi: { ...actual.listeningApi, ...listening } };
});
vi.mock("@/components/modules/slots", () => ({ ModuleSlot: () => null }));
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, workspaceApi: { ...actual.workspaceApi, ...workspace }, tracksApi: { ...actual.tracksApi, byIds: async () => ({ items: [] }) }, rewindApi: { ...actual.rewindApi, periods: async () => ({ years: [], months: [] }) } };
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
beforeEach(() => {
  // jsdom has neither of them, and Radix' select asks for both
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.scrollIntoView ??= () => {};
  permissions = ["library.stream"];
  pathname = "/insights";
  search = "";
  guest = null;
  for (const fn of [...Object.values(api), ...Object.values(listening), ...Object.values(router), ...Object.values(workspace)]) fn.mockReset();
  api.status.mockResolvedValue(insightsStatus());
  api.vocabulary.mockResolvedValue(insightsVocabulary({ datasets: [{ ...HISTORY_DAYS, key: "listening" }] }));
  api.methodology.mockResolvedValue(methodology());
  api.savePreferences.mockResolvedValue(insightsPreferences());
  workspace.workspace.mockResolvedValue({ insights: true });
  api.query.mockResolvedValue(insightsResult());
  for (const [name, fn] of Object.entries(listening)) fn.mockImplementation(answering[name as keyof typeof answering] as never);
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
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Period" })).toHaveFocus()); // the list's item is gone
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
    expect(listening.overview.mock.calls[0][0]).toMatchObject({ filters: { field: "weekday", op: "in", value: ["6", "7"] } });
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

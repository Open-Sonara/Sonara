import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { dimensionColumn, insightsResult, insightsStatus, insightsVocabulary, metricColumn, row } from "@/lib/insights/fixtures";
import { answerOf, dashboard, PRESETS } from "@/lib/insights/w4/fixtures";
import { useDrafts } from "@/lib/insights/w4/drafts";
import { expectAccessible, refusal, renderWithQueries } from "@/lib/insights/w4/testing";
import type { DashboardAsk, DashboardConfig, DashboardData } from "@/lib/insights/w4/types";
import { span } from "@/lib/insights/fixtures";
import { MethodologyProvider } from "../methodology";
import { DashboardPage } from "./dashboard-page";
import { DashboardsPage } from "./dashboards-page";

let search = "";
const { api, dashboards, reports, router } = vi.hoisted(() => ({
  api: { status: vi.fn(), vocabulary: vi.fn(), methodology: vi.fn(), filters: vi.fn() },
  dashboards: { list: vi.fn(), get: vi.fn(), create: vi.fn(), update: vi.fn(), data: vi.fn(), preview: vi.fn(), widgets: vi.fn(), templates: vi.fn(), fromTemplate: vi.fn(), order: vi.fn(), remove: vi.fn(), snapshot: vi.fn() },
  reports: { create: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/insights/dashboards/d1", useSearchParams: () => new URLSearchParams(search) }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "playlists.create"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream", "playlists.create"] } }) }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/insights/w4/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/w4/api")>();
  return { ...actual, dashboardsApi: { ...actual.dashboardsApi, ...dashboards }, reportsApi: { ...actual.reportsApi, ...reports }, extensionsApi: { ...actual.extensionsApi, list: async () => ({ items: [] }) } };
});

const data = (ids: readonly string[]): DashboardData => ({ dashboard_id: "d1", version: 1, period: span(), waiting: [], widgets: ids.map((id) => answerOf(id)) });
const ids = (config: DashboardConfig) => config.sections.map((s) => s.widgets.map((w) => w.id));

beforeEach(() => {
  vi.clearAllMocks();
  search = "";
  useDrafts.setState({ drafts: {} });
  api.status.mockResolvedValue(insightsStatus());
  api.vocabulary.mockResolvedValue(insightsVocabulary());
  api.filters.mockResolvedValue({ items: [] });
  dashboards.list.mockResolvedValue({ items: [dashboard()], limit: 12 });
  dashboards.get.mockResolvedValue(dashboard());
  dashboards.widgets.mockResolvedValue({ items: PRESETS });
  dashboards.templates.mockResolvedValue({ items: [] });
  dashboards.data.mockImplementation(async (_: string, ask: DashboardAsk) => data(ask.widgets ?? []));
  dashboards.preview.mockImplementation(async (config: DashboardConfig) => data(config.sections[0].widgets.map((w) => w.id)));
});

describe("One dashboard", () => {
  const open = async () => {
    const view = renderWithQueries(<MethodologyProvider><DashboardPage id="d1" /></MethodologyProvider>);
    await screen.findAllByText("139 plays");
    return view;
  };

  it("shows each widget with its own answer, and what somebody wrote", async () => {
    await open();
    expect(screen.getByRole("article", { name: "Notes" })).toHaveTextContent("Some words.");
    expect(dashboards.data).toHaveBeenCalledWith("d1", { widgets: ["a"] });
    await expectAccessible();
  });

  it("puts nothing above a text without a title, and names it by how it begins", async () => {
    dashboards.get.mockResolvedValue(dashboard({ config: { sections: [{ title: "", widgets: [{ id: "a", type: "stat", title: "Good", preset: "plays" }, { id: "t", type: "text", title: "", options: { text: "## At a glance" } }] }] } }));
    await open();
    expect(within(screen.getByRole("article", { name: "At a glance" })).getAllByRole("heading").map((h) => h.textContent)).toEqual(["At a glance"]);
    await userEvent.click(screen.getByTestId("dashboard-edit"));
    expect(screen.getByRole("button", { name: "Move “At a glance”" })).toBeInTheDocument();
  });

  it("keeps the page when one widget fails, and asks only for that one again", async () => {
    dashboards.get.mockResolvedValue(dashboard({ config: { sections: [{ title: "", widgets: [{ id: "a", type: "stat", title: "Good", preset: "plays" }, { id: "c", type: "stat", title: "Bad", preset: "tracks" }] }] } }));
    dashboards.data.mockImplementation(async (_: string, ask: DashboardAsk) => ({ ...data(ask.widgets ?? []), widgets: (ask.widgets ?? []).map((id) => (id === "c" && !ask.fresh && dashboards.data.mock.calls.length === 1 ? answerOf(id, { state: "failed", result: null, query: null, error: { code: "internal", message: "Something went wrong." } }) : answerOf(id))) }));
    await open();
    const bad = screen.getByRole("article", { name: "Bad" });
    expect(within(bad).getByTestId("widget-problem")).toHaveTextContent("Something went wrong.");
    await userEvent.click(within(bad).getByRole("button", { name: "Try again" }));
    expect(await within(bad).findByText("139 plays")).toBeInTheDocument();
    expect(dashboards.data.mock.calls[1][1].widgets).toEqual(["c"]);
  });

  it("makes a playlist of a list of tracks, and says when nothing is known of what it divides by", async () => {
    const tracks = insightsResult({ columns: [dimensionColumn("track", "Track", { type: "entity", entity: "track" }), metricColumn("plays", "Plays")], rows: [row({ track: ["t1", "Dawn"] }, { plays: 4 })] });
    const query = { dataset: "listening", metrics: ["plays"], dimensions: ["track"], period: { preset: "last_30" as const } };
    const genres = insightsResult({ columns: [dimensionColumn("genre", "Genre"), metricColumn("plays", "Plays")], rows: [row({ genre: [null, "Not known"] }, { plays: 4 })], coverage: [{ key: "genre", known: 0, total: 4, of: "plays", since: null }] });
    dashboards.get.mockResolvedValue(dashboard({ config: { sections: [{ title: "", widgets: [{ id: "a", type: "table", title: "Top tracks", query }, { id: "g", type: "bar", title: "Top genres", query: { ...query, dimensions: ["genre"] } }] }] } }));
    dashboards.data.mockImplementation(async (_: string, ask: DashboardAsk) => ({ ...data([]), widgets: (ask.widgets ?? []).map((id) => answerOf(id, { query, result: id === "a" ? tracks : genres })) }));
    renderWithQueries(<MethodologyProvider><DashboardPage id="d1" /></MethodologyProvider>);
    expect(await screen.findByTestId("widget-unknown")).toHaveTextContent("Genre isn’t known for any of the 4 plays.");
    const menu = screen.getByRole("button", { name: "More about “Top tracks”" });
    await userEvent.click(menu);
    await userEvent.click(screen.getByRole("menuitem", { name: "Make a playlist" }));
    const dialog = await screen.findByTestId("playlist-dialog");
    expect(within(dialog).getByLabelText("Name")).toHaveValue(`Top tracks, ${tracks.period.label}`);
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(menu).toHaveFocus());
  });

  it("takes the period of the address for this time only", async () => {
    search = "period=last_7&compare=previous";
    await open();
    expect(dashboards.data).toHaveBeenCalledWith("d1", { widgets: ["a"], period: { preset: "last_7" }, compare: "previous" });
    await userEvent.click(within(screen.getByTestId("dashboard-overridden")).getByRole("button"));
    expect(router.replace).toHaveBeenCalledWith("/insights/dashboards/d1", { scroll: false });
  });

  it("moves with the arrow keys, says where to, keeps the focus and can be undone", async () => {
    await open();
    await userEvent.click(screen.getByTestId("dashboard-edit"));
    const grip = screen.getByRole("button", { name: "Move “Plays”" });
    grip.focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(ids(useDrafts.getState().drafts.d1.config)).toEqual([["b", "a"]]);
    expect(screen.getByText("Plays: place 2 of 2")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Move “Plays”" })).toHaveFocus());
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(ids(useDrafts.getState().drafts.d1.config)).toEqual([["a", "b"]]);
    await expectAccessible();
  });

  it("takes a widget away, moves the focus on and saves the rest", async () => {
    dashboards.update.mockImplementation(async (_: string, body: { config: DashboardConfig }) => dashboard({ version: 2, config: body.config }));
    await open();
    await userEvent.click(screen.getByTestId("dashboard-edit"));
    expect(screen.getByTestId("dashboard-save")).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Remove “Plays”" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Move “Notes”" })).toHaveFocus());
    await userEvent.click(screen.getByTestId("dashboard-save"));
    await waitFor(() => expect(useDrafts.getState().drafts.d1).toBeUndefined());
    expect(dashboards.update.mock.calls[0][1]).toMatchObject({ version: 1 });
    expect(ids(dashboards.update.mock.calls[0][1].config)).toEqual([["b"]]);
    await waitFor(() => expect(screen.getByRole("heading", { name: "Mine" })).toHaveFocus());
  });

  it("asks which one to keep when it was saved elsewhere, and loses neither", async () => {
    dashboards.update.mockRejectedValueOnce(refusal(409, "conflict", { current_version: 4 }));
    await open();
    await userEvent.click(screen.getByTestId("dashboard-edit"));
    await userEvent.click(screen.getByRole("button", { name: "Remove “Notes”" }));
    await userEvent.click(screen.getByTestId("dashboard-save"));
    const dialog = await screen.findByTestId("insights-conflict");
    await expectAccessible(dialog);
    expect(ids(useDrafts.getState().drafts.d1.config)).toEqual([["a"]]);
    dashboards.get.mockResolvedValue(dashboard({ version: 4 }));
    dashboards.update.mockImplementation(async (_: string, body: { config: DashboardConfig }) => dashboard({ version: 5, config: body.config }));
    await userEvent.click(within(dialog).getByRole("button", { name: /Mine/ }));
    await waitFor(() => expect(dashboards.update).toHaveBeenLastCalledWith("d1", expect.objectContaining({ version: 4 })));
    await waitFor(() => expect(screen.queryByTestId("insights-conflict")).toBeNull());
  });

  it("says at the widget what the server didn't accept", async () => {
    dashboards.update.mockRejectedValue(refusal(422, "validation_error", { fields: { "config.sections[0].widgets[0].type": ["doesn’t fit this question"] } }));
    await open();
    await userEvent.click(screen.getByTestId("dashboard-edit"));
    await userEvent.click(screen.getByRole("button", { name: "Remove “Notes”" }));
    await userEvent.click(screen.getByTestId("dashboard-save"));
    expect(await within(screen.getByRole("article", { name: "Plays" })).findByRole("alert")).toHaveTextContent(/fit this question/);
  });

  it("is shared as it's saved: not while it is changed, nor without widgets", async () => {
    const view = await open();
    expect(screen.getByTestId("insights-share")).toHaveAccessibleName("Share");
    await userEvent.click(screen.getByTestId("dashboard-edit"));
    expect(screen.queryByTestId("insights-share")).toBeNull();
    view.unmount();
    useDrafts.setState({ drafts: {} });
    dashboards.get.mockResolvedValue(dashboard({ config: { sections: [] } }));
    renderWithQueries(<MethodologyProvider><DashboardPage id="d1" /></MethodologyProvider>);
    expect(await screen.findByText("No widgets yet")).toBeInTheDocument();
    expect(screen.queryByTestId("insights-share")).toBeNull();
  });

  it("offers nothing that changes it to people who may not", async () => {
    api.status.mockResolvedValue(insightsStatus({ can_create: false }));
    await open();
    expect(screen.queryByTestId("dashboard-edit")).toBeNull();
    expect(screen.queryByTestId("insights-share")).toBeNull();
    await userEvent.click(screen.getByTestId("dashboard-menu"));
    expect(screen.queryByRole("menuitem", { name: "Delete" })).toBeNull();
    expect(screen.getByRole("menuitem", { name: "Count everything again" })).toBeInTheDocument();
  });

  it("says when it isn't there", async () => {
    dashboards.get.mockRejectedValue(refusal(404, "not_found"));
    renderWithQueries(<MethodologyProvider><DashboardPage id="d1" /></MethodologyProvider>);
    expect(await screen.findByText("This dashboard isn’t there")).toBeInTheDocument();
  });

  it("shows what a module gave as its own, and a way on when it isn't turned on", async () => {
    dashboards.get.mockResolvedValue(dashboard({ config: { sections: [{ title: "", widgets: ["m", "n"].map((id) => ({ id, type: "module" as const, title: id === "n" ? "Off" : "Trend", options: { module: { module_id: "insight", key: id } } })) }] } }));
    dashboards.data.mockImplementation(async () => ({
      ...data([]),
      widgets: [
        answerOf("m", { type: "module", result: null, query: null, module: { module_id: "insight", module_name: "Insight", key: "trend", kind: "widget", label: "Trend", status: "ready", title: null, blocks: [{ type: "text", text: "Up since May" }], from: "2026-11-19", to: "2026-12-18", computed_at: "2026-12-18T10:00:00Z", stale: false, warning: null, job_id: null } }),
        answerOf("n", { type: "module", state: "failed", result: null, query: null, error: { code: "module_not_allowed", message: "Turn it on first." } }),
      ],
    }));
    renderWithQueries(<MethodologyProvider><DashboardPage id="d1" /></MethodologyProvider>);
    const trend = await screen.findByRole("article", { name: "Trend" });
    expect(await within(trend).findByText("Up since May")).toBeInTheDocument();
    expect(within(trend).getByTestId("from-module")).toHaveTextContent("From Insight");
    const off = screen.getByRole("article", { name: "Off" });
    expect(within(off).queryByTestId("from-module")).toBeNull();
    expect(within(off).getByRole("link", { name: "What modules add, and what they get" })).toHaveAttribute("href", "/insights/settings/modules");
  });
});

describe("All dashboards", () => {
  it("goes to the one that opens first, with the period of the address", async () => {
    search = "period=last_7";
    dashboards.list.mockResolvedValue({ items: [dashboard(), dashboard({ id: "d2", is_default: true })], limit: 12 });
    renderWithQueries(<DashboardsPage />);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/insights/dashboards/d2?period=last_7"));
  });

  it("lists them with the templates, and says what one can't have here", async () => {
    search = "all=1";
    dashboards.templates.mockResolvedValue({
      items: [
        { key: "overview", name: "Personal overview", description: "How much.", icon: "chart-line", available: true, widgets: ["Plays", "Genres"], left_out: [{ title: "Quality", reason: "needs quality.use" }] },
        { key: "storage", name: "Storage", description: "", icon: "hard-drive", available: false, widgets: [], left_out: [] },
      ],
    });
    dashboards.fromTemplate.mockResolvedValue({ dashboard: dashboard({ id: "new" }), left_out: [] });
    renderWithQueries(<DashboardsPage />);
    expect(await screen.findByTestId("dashboard-row")).toHaveTextContent("2 widgets");
    expect(await screen.findByText(/needs quality.use/)).toBeInTheDocument();
    expect(screen.getByText(/Not possible here yet.*Storage/)).toBeInTheDocument();
    await expectAccessible();
    await userEvent.click(screen.getByRole("button", { name: "Use “Personal overview”" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/insights/dashboards/new"));
  });

  it("opens a new one ready to be filled", async () => {
    dashboards.list.mockResolvedValue({ items: [], limit: 12 });
    dashboards.create.mockResolvedValue(dashboard({ id: "new", name: "Evenings" }));
    renderWithQueries(<DashboardsPage />);
    await userEvent.click(await screen.findByTestId("dashboards-new"));
    await userEvent.click(screen.getByRole("button", { name: "Make it" }));
    expect(screen.getByText("Give it a name.")).toBeInTheDocument();
    await userEvent.type(screen.getByRole("textbox", { name: "Name" }), "Evenings");
    await userEvent.click(screen.getByRole("button", { name: "Make it" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/insights/dashboards/new"));
    expect(useDrafts.getState().drafts.new).toBeDefined();
  });

  it("says when there can't be more", async () => {
    dashboards.list.mockResolvedValue({ items: [dashboard()], limit: 1 });
    renderWithQueries(<DashboardsPage />);
    expect(await screen.findByText(/as many dashboards as this server allows/)).toBeInTheDocument();
    expect(await screen.findByTestId("dashboards-new")).toBeDisabled();
  });
});

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ANSWERS from "@/lib/insights/chart/engine-answers.json";
import { insightsStatus, insightsVocabulary, span } from "@/lib/insights/fixtures";
import type { InsightsResult } from "@/lib/insights/types";
import { answerOf, PRESETS, SONGS } from "@/lib/insights/w4/fixtures";
import { expectAccessible, refusal, renderWithQueries } from "@/lib/insights/w4/testing";
import type { DashboardConfig, InsightsExtension, Widget } from "@/lib/insights/w4/types";
import { WidgetBuilder } from "./widget-builder";

const { api, dashboards, extensions } = vi.hoisted(() => ({
  api: { status: vi.fn(), vocabulary: vi.fn(), filters: vi.fn() },
  dashboards: { preview: vi.fn(), widgets: vi.fn() },
  extensions: { list: vi.fn() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/insights/dashboards/d1", useSearchParams: () => new URLSearchParams() }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] } }) }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/insights/w4/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/w4/api")>();
  return { ...actual, dashboardsApi: { ...actual.dashboardsApi, ...dashboards }, extensionsApi: { ...actual.extensionsApi, ...extensions } };
});

const FRAME = { period: null, compare: null, filters: null };
const result = (name: keyof typeof ANSWERS) => ANSWERS[name] as unknown as InsightsResult;
const extension = (over: Partial<InsightsExtension> = {}): InsightsExtension => ({ id: "module:insight:trend", module_id: "insight", module_name: "Insight", key: "trend", kind: "widget", kind_label: "Widget", label: "Trend", description: "Where it goes.", personal: false, inputs: [], fields: {}, allowed: true, chosen_inputs: [], settings: {}, available: true, problem: null, unit: null, file: null, can_refresh: true, computed_at: null, warning: null, ...over });
let done: ReturnType<typeof vi.fn<(widget: Widget) => void>>;

beforeEach(() => {
  vi.clearAllMocks();
  done = vi.fn<(widget: Widget) => void>();
  api.status.mockResolvedValue(insightsStatus());
  api.filters.mockResolvedValue({ items: [] });
  api.vocabulary.mockResolvedValue(insightsVocabulary({ datasets: [SONGS], widget_types: ["Number", "Bars", "Line", "Table"].map((label, i) => ({ id: ["stat", "bar", "line", "table"][i], label, dimensions: [0, 3], metrics: [1, 6], parts: false, time: false, query: true })) }));
  dashboards.widgets.mockResolvedValue({ items: PRESETS });
  extensions.list.mockResolvedValue({ items: [] });
  dashboards.preview.mockImplementation(async (config: DashboardConfig) => {
    const [w] = config.sections[0].widgets;
    return { dashboard_id: null, version: null, period: span(), waiting: [], widgets: [answerOf(w.id, { result: result(w.query?.dimensions?.length ? "ranking" : "number") })] };
  });
});
const open = (widget?: Widget) => renderWithQueries(<WidgetBuilder widget={widget} frame={FRAME} onDone={done} onClose={vi.fn()} />);

describe("Adding a widget", () => {
  it("takes a ready-made one with a preview of one's own numbers", async () => {
    open();
    expect(await screen.findByText("Nothing chosen yet")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Tracks in the library/ }));
    await waitFor(() => expect(within(screen.getByTestId("builder-preview")).queryByText("Nothing chosen yet")).toBeNull());
    await expectAccessible(screen.getByRole("dialog"));
    await userEvent.type(screen.getByTestId("builder-title"), "How many");
    await userEvent.click(screen.getByRole("button", { name: "Add to the dashboard" }));
    expect(done).toHaveBeenCalledWith({ id: "new", type: "stat", title: "How many", preset: "tracks", size: { w: 1, h: 1 }, options: {} });
  });

  it("asks a question of one's own, draws what fits and says why the rest doesn't", async () => {
    open();
    await userEvent.click(await screen.findByTestId("builder-question"));
    expect(await screen.findByRole("radio", { name: "Number" })).toBeChecked();
    await userEvent.click(await screen.findByText(/Why not the other/));
    expect(screen.getByText("Line", { selector: "dt" }).nextElementSibling).not.toBeEmptyDOMElement();
    expect(screen.queryByRole("radio", { name: "Line" })).toBeNull();
    await userEvent.click(screen.getByRole("combobox", { name: "Choose how to split it" }));
    await userEvent.click(screen.getByRole("option", { name: "Artist" }));
    await waitFor(() => expect(screen.getByRole("radio", { name: "Bars" })).toBeChecked());
    await userEvent.click(screen.getByRole("button", { name: "Add to the dashboard" }));
    expect(done.mock.calls[0][0]).toMatchObject({ type: "bar", query: { dataset: "songs", metrics: ["tracks"], dimensions: ["artist"], limit: 10 }, size: { w: 2, h: 1 } });
  });

  it("says what can't be asked, and doesn't add it", async () => {
    dashboards.preview.mockRejectedValue(refusal(422, "validation_error", { fields: { "config.sections[0].widgets[0].query.metrics": ["can’t be added up like this"] } }));
    open();
    await userEvent.click(await screen.findByTestId("builder-question"));
    expect(await screen.findByTestId("builder-problem")).toHaveTextContent(/added up like this/);
    expect(screen.getByRole("button", { name: "Add to the dashboard" })).toBeDisabled();
  });

  it("writes a text with its own look", async () => {
    open();
    await userEvent.click(await screen.findByTestId("builder-text"));
    await userEvent.type(screen.getByTestId("builder-text-input"), "# Plans");
    expect(within(screen.getByTestId("builder-preview")).getByRole("heading", { name: "Plans" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Add to the dashboard" }));
    expect(done.mock.calls[0][0]).toMatchObject({ type: "text", options: { text: "# Plans" } });
  });

  it("offers what modules add, and says which need to be turned on first", async () => {
    extensions.list.mockResolvedValue({ items: [extension(), extension({ key: "own", label: "Own", id: "x", personal: true, allowed: false }), extension({ key: "cost", label: "Cost", kind: "billing" })] });
    open();
    await userEvent.click(await screen.findByTestId("builder-module"));
    expect(screen.getByRole("button", { name: /Own/ })).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Cost/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /Trend/ }));
    await userEvent.click(screen.getByRole("button", { name: "Add to the dashboard" }));
    expect(done.mock.calls[0][0]).toMatchObject({ type: "module", options: { module: { module_id: "insight", key: "trend" } } });
  });

  it("opens one there is as it is", async () => {
    open({ id: "w7", type: "bar", title: "Mine", query: { dataset: "songs", metrics: ["tracks"], dimensions: ["artist"], limit: 5 }, size: { w: 4, h: 2 } });
    expect(await screen.findByTestId("builder-title")).toHaveValue("Mine");
    await waitFor(() => expect(screen.getByRole("radio", { name: "Bars" })).toBeChecked());
    await userEvent.click(screen.getByRole("button", { name: /Save|Change|Use|Done|Keep/ }));
    expect(done.mock.calls[0][0]).toMatchObject({ type: "bar", title: "Mine", size: { w: 4, h: 2 }, query: { limit: 5 } });
  });
});

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CATALOG, field } from "@/lib/flow/editor/test-catalog";
import type { FlowField, FlowGraph } from "@/lib/flow/types";
import { insightsStatus, insightsVocabulary } from "@/lib/insights/fixtures";
import { PRESETS, report, SONGS } from "@/lib/insights/w4/fixtures";
import { expectAccessible, renderWithQueries } from "@/lib/insights/w4/testing";
import { useEntityLists } from "./entity-picker";
import { FieldInput } from "./field-input";

const { api, reports, dashboards, designs } = vi.hoisted(() => ({
  api: { status: vi.fn(), vocabulary: vi.fn() },
  reports: { list: vi.fn(), get: vi.fn() },
  dashboards: { list: vi.fn(), widgets: vi.fn() },
  designs: { list: vi.fn() },
}));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/insights/w4/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/w4/api")>();
  return { ...actual, reportsApi: { ...actual.reportsApi, ...reports }, dashboardsApi: { ...actual.dashboardsApi, ...dashboards }, cardDesignsApi: designs };
});

const REPORT = "01a28b7a-9f31-735c-a62f-eb032cd4fe26";
const GRAPH = { nodes: [{ id: "make", type: "action.insights.run_report", config: { report_id: REPORT } }], edges: [], groups: [], notes: [], variables: [] } as unknown as FlowGraph;

function Field({ f, type, config, onValue }: { f: FlowField; type: string; config: Record<string, unknown>; onValue: (value: unknown) => void }) {
  const [value, setValue] = useState(config[f.key]);
  const lists = useEntityLists(new Set(["insights_report"]), CATALOG);
  const env = { catalog: CATALOG, variables: [], graphVariables: [], lists, labels: {}, onLabel: () => undefined, config: { ...config, [f.key]: value }, readOnly: false, step: { type, graph: GRAPH } };
  const change = (next: unknown) => {
    setValue(next);
    onValue(next);
  };
  return <FieldInput field={f} value={value} onChange={change} env={env} control={{ id: "x", "aria-invalid": undefined, "aria-describedby": undefined }} />;
}

beforeEach(() => {
  vi.clearAllMocks();
  api.status.mockResolvedValue(insightsStatus());
  api.vocabulary.mockResolvedValue(insightsVocabulary({ datasets: [SONGS] }));
  dashboards.widgets.mockResolvedValue({ items: PRESETS });
  const mine = report({ id: REPORT, name: "Monthly", config: { widgets: [{ id: "w1", type: "table", title: "Best", query: { dataset: "songs", metrics: ["tracks"], dimensions: ["artist"] } }, { id: "t", type: "text", title: "Words" }] } });
  reports.list.mockResolvedValue({ items: [mine], received: [], limit: 20 });
  reports.get.mockResolvedValue(mine);
  designs.list.mockResolvedValue({ items: [{ ref: "ink", name: "Ink", description: null, own: false, is_default: true }, { ref: "u1", name: "Night", description: null, own: true, is_default: false }] });
});

describe("A part of a report", () => {
  const NUMBER = "condition.insights.report_number";
  it("is chosen from the report an earlier step makes, with its numbers by name", async () => {
    const onValue = vi.fn();
    const widget = field("widget", "text", { expressions: true, required: true });
    const view = renderWithQueries(<Field f={widget} type={NUMBER} config={{ run_id: "{{nodes.make.run_id}}" }} onValue={onValue} />);
    await userEvent.click(screen.getByRole("button", { name: /^Widget/ }));
    await userEvent.click(await screen.findByRole("option", { name: /Best/ }));
    expect(onValue).toHaveBeenCalledWith("w1");
    expect(screen.queryByRole("option", { name: /Words/ })).toBeNull();
    expect(screen.queryByText(/only the workflow knows/)).toBeNull();
    await expectAccessible();
    view.unmount();
    renderWithQueries(<Field f={field("metric", "text", { expressions: true, required: true })} type={NUMBER} config={{ run_id: "{{nodes.make.run_id}}", widget: "w1" }} onValue={onValue} />);
    await userEvent.click(screen.getByRole("button", { name: /^Metric/ }));
    await userEvent.click(await screen.findByRole("option", { name: "Tracks" }));
    expect(onValue).toHaveBeenLastCalledWith("tracks");
  });
  it("of the report that starts the workflow: after choosing one to look at", async () => {
    const onValue = vi.fn();
    renderWithQueries(<Field f={field("widget", "text", { expressions: true })} type="action.insights.export" config={{ source: "report", run_id: "{{trigger.run_id}}" }} onValue={onValue} />);
    expect(screen.getByText(/only the workflow knows when it runs/)).toBeInTheDocument();
    expect(reports.get).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /^Report to choose the widget from/ }));
    await userEvent.click(await screen.findByRole("option", { name: /Monthly/ }));
    expect(onValue).not.toHaveBeenCalled(); // only to look at
    await userEvent.click(screen.getByRole("button", { name: /^Widget/ }));
    await userEvent.click(await screen.findByRole("option", { name: /Best/ }));
    expect(onValue).toHaveBeenLastCalledWith("w1");
    await userEvent.click(screen.getByRole("button", { name: "Leave it empty" }));
    expect(onValue).toHaveBeenLastCalledWith("");
  });
  it("can still be a value of the workflow", async () => {
    const onValue = vi.fn();
    renderWithQueries(<Field f={field("widget", "text", { expressions: true })} type={NUMBER} config={{ run_id: "{{nodes.make.run_id}}", widget: "{{ vars.part }}" }} onValue={onValue} />);
    expect(screen.getByRole("combobox")).toHaveValue("{{ vars.part }}");
    await userEvent.click(screen.getByRole("button", { name: "Choose instead" }));
    expect(onValue).toHaveBeenCalledWith(null);
  });
});

it("a report is chosen from one's own", async () => {
  const onValue = vi.fn();
  renderWithQueries(<Field f={field("report_id", "insights_report", { label: "Report" })} type="action.insights.run_report" config={{}} onValue={onValue} />);
  await waitFor(() => expect(reports.list).toHaveBeenCalled());
  await userEvent.click(screen.getByRole("button", { name: /^Report/ }));
  await userEvent.click(await screen.findByRole("option", { name: /Monthly/ }));
  expect(onValue).toHaveBeenCalledWith(REPORT);
});

it("a card's design is chosen by name", async () => {
  const onValue = vi.fn();
  renderWithQueries(<Field f={field("design", "text", { expressions: true })} type="action.insights.card" config={{}} onValue={onValue} />);
  expect(screen.getByRole("button", { name: /The one you use/ })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: /^Design/ }));
  expect(within(await screen.findByRole("option", { name: /Night/ })).getByText("yours")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("option", { name: /Ink/ }));
  expect(onValue).toHaveBeenCalledWith("ink");
});

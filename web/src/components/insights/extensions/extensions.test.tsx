import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { insightsStatus } from "@/lib/insights/fixtures";
import { extension } from "@/lib/insights/w4/fixtures";
import { expectAccessible, refusal, renderWithQueries } from "@/lib/insights/w4/testing";
import type { InsightsExtension } from "@/lib/insights/w4/types";
import { ExtensionsPage, ModulesSection } from "./extensions-page";

const { api, toast } = vi.hoisted(() => ({
  api: { list: vi.fn(), turnOn: vi.fn(), turnOff: vi.fn(), content: vi.fn(), refresh: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));
let permissions: string[] = [];
let today = "2026-12-18";
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/insights/w4/api", () => ({ extensionsApi: api }));
vi.mock("@/lib/insights/use-insights", async (original) => ({ ...(await original<typeof import("@/lib/insights/use-insights")>()), useInsightsStatus: () => ({ data: insightsStatus({ today }) }) }));

let items: InsightsExtension[] = [];
const WIDGET = extension({ key: "map", label: "Where you walked", kind: "widget", kind_label: "A widget", inputs: [], allowed: true, computed_at: null });
const ROOM = { target: { type: "string", title: "Where to", required: true }, goal: { type: "integer", title: "Goal", minimum: 1, default: 10 } };

beforeEach(() => {
  permissions = ["library.stream"];
  today = "2026-12-18";
  items = [extension()];
  for (const fn of [...Object.values(api), ...Object.values(toast)]) fn.mockReset();
  api.list.mockImplementation(async () => ({ items }));
  api.turnOn.mockImplementation(async (_id: string, key: string, body: { inputs: string[]; settings: object }) => {
    items = items.map((e) => (e.key === key ? { ...e, allowed: true, chosen_inputs: body.inputs, settings: { ...body.settings } } : e));
    return items.find((e) => e.key === key);
  });
  api.turnOff.mockImplementation(async (_id: string, key: string) => {
    items = items.map((e) => (e.key === key ? { ...e, allowed: false, chosen_inputs: [], settings: {} } : e));
  });
});
const row = (label: string) => screen.getAllByTestId("extension").find((r) => within(r).queryByText(label))!;

describe("what modules add", () => {
  it("is turned on with the totals somebody ticks, and with nothing ticked beforehand", async () => {
    renderWithQueries(<ExtensionsPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Turn on “Steps while listening”" }));
    const dialog = screen.getByRole("dialog", { name: "Turn on “Steps while listening”?" });
    for (const box of within(dialog).getAllByRole("checkbox")) expect(box).not.toBeChecked();
    expect(within(dialog).getByRole("checkbox", { name: "Days" })).toHaveAccessibleDescription("How long you listened on each day.");
    expect(dialog).toHaveTextContent("totals, never single plays");
    await expectAccessible();
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "Days" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Turn on" }));
    expect(api.turnOn).toHaveBeenCalledWith("org.example.module", "steps", { inputs: ["days"], settings: {} });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(row("Steps while listening")).toHaveTextContent("Gets: Days.");
    expect(row("Steps while listening")).toHaveTextContent("Waiting for the first answer…");
    // What opened the dialog is gone: the row's menu has the focus
    await waitFor(() => expect(screen.getByRole("button", { name: "More about “Steps while listening”" })).toHaveFocus());
    await expectAccessible();
  });

  it("asks for what a module needs to know, and shows what the server refuses beside it", async () => {
    items = [extension({ key: "steps", inputs: [], fields: ROOM })];
    renderWithQueries(<ExtensionsPage />);
    await userEvent.click(await screen.findByTestId("extension-on"));
    expect(screen.getByRole("dialog")).toHaveTextContent("gets no numbers of yours");
    await userEvent.click(screen.getByTestId("extension-save"));
    expect(api.turnOn).not.toHaveBeenCalled(); // "Where to" is needed
    api.turnOn.mockRejectedValueOnce(Object.assign(refusal(422, "validation_error", { fields: { "settings.target": ["There’s no such place."] } })));
    await userEvent.type(screen.getByRole("textbox", { name: /Where to/ }), "Nowhere");
    await userEvent.click(screen.getByTestId("extension-save"));
    expect(api.turnOn).toHaveBeenCalledWith("org.example.module", "steps", { inputs: [], settings: expect.objectContaining({ target: "Nowhere" }) });
    expect(await screen.findByText("There’s no such place.")).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("is turned off after saying what's deleted", async () => {
    items = [extension({ allowed: true, chosen_inputs: ["days", "artists"], computed_at: "2026-12-18T08:00:00+00:00" })];
    renderWithQueries(<ExtensionsPage />);
    expect(await screen.findByText("Gets: Days, Artists.")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("extension-menu"));
    await userEvent.click(screen.getByRole("menuitem", { name: "Turn off" }));
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("what it said is deleted here");
    await userEvent.click(within(dialog).getByRole("button", { name: "Turn off" }));
    expect(api.turnOff).toHaveBeenCalledWith("org.example.module", "steps");
    await waitFor(() => expect(screen.getByTestId("extension-on")).toHaveFocus());
  });

  it("keeps what's on when turning it off fails", async () => {
    items = [extension({ allowed: true })];
    api.turnOff.mockRejectedValueOnce(refusal(500, "internal_error"));
    renderWithQueries(<ExtensionsPage />);
    await userEvent.click(await screen.findByTestId("extension-menu"));
    await userEvent.click(screen.getByRole("menuitem", { name: "Turn off" }));
    await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Turn off" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(screen.getByText("On")).toBeInTheDocument();
  });

  it("shows what a widget of a module says, and asks again", async () => {
    items = [WIDGET];
    const said = { module_id: "org.example.module", module_name: "Example Module", key: "map", kind: "widget", label: "Where you walked", status: "ready", title: "Your walks", from: "2026-11-19", to: "2026-12-18", computed_at: "2026-12-18T08:00:00+00:00", stale: false, warning: null, job_id: null };
    api.content.mockResolvedValue({ ...said, blocks: [{ type: "text", text: "Three walks." }] });
    renderWithQueries(<ExtensionsPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Show “Where you walked”" }));
    const dialog = await screen.findByRole("dialog", { name: "Your walks" });
    expect(api.content).toHaveBeenCalledWith("org.example.module", "map", { from: "2026-11-19", to: "2026-12-18" });
    expect(dialog).toHaveTextContent("Three walks.");
    expect(dialog).toHaveTextContent("From Example Module, about the last 30 days.");
    await expectAccessible();
    api.refresh.mockResolvedValue({ job: {} });
    api.content.mockResolvedValue({ ...said, blocks: [], status: "failed", warning: { message: "The module didn’t answer." } });
    await userEvent.click(within(dialog).getByRole("button", { name: "Ask again" }));
    expect(api.refresh).toHaveBeenCalledWith("org.example.module", "map", { from: "2026-11-19", to: "2026-12-18" });
    expect(await within(dialog).findByText("The module didn’t answer.")).toBeInTheDocument();
  });

  it("says why a module isn't asked, and has no switch for what isn't about a person", async () => {
    items = [extension({ available: false, problem: "disabled" }), extension({ module_id: "b", module_name: "Costs", key: "bill", label: "The host's bill", kind: "billing", kind_label: "Real costs", personal: false, inputs: [], allowed: true, computed_at: null })];
    const view = renderWithQueries(<ExtensionsPage />);
    expect(await screen.findByTestId("extension-problem")).toHaveTextContent("This module is turned off, so it isn’t asked. An administrator can change that.");
    expect(screen.queryByTestId("extension-on")).toBeNull();
    expect(row("The host's bill")).toHaveTextContent("About this server, not about you.");
    expect(screen.queryByRole("link", { name: "About the module" })).toBeNull();
    view.unmount();
    permissions = ["system.manage"];
    renderWithQueries(<ExtensionsPage />);
    expect((await screen.findAllByRole("link", { name: "About the module" }))[0]).toHaveAttribute("href", "/settings/modules/org.example.module");
  });

  it("has a way on when there's nothing, when it fails and when Insights is off", async () => {
    items = [];
    let view = renderWithQueries(<ExtensionsPage />);
    expect(await screen.findByText("No module adds anything to Insights")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Open the directory" })).toBeNull();
    view.unmount();
    api.list.mockRejectedValueOnce(refusal(429, "rate_limited"));
    view = renderWithQueries(<ExtensionsPage />);
    expect(await screen.findByText("Couldn’t load what modules add")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Try again|Retry/ }));
    expect(await screen.findByText("No module adds anything to Insights")).toBeInTheDocument();
    view.unmount();
    api.list.mockRejectedValue(refusal(409, "insights_disabled", { reason: "server" }));
    renderWithQueries(<ExtensionsPage />);
    expect(await screen.findByText(/off/i)).toBeInTheDocument();
  });
});

describe("in the settings", () => {
  it("is named only once a module adds something", async () => {
    items = [];
    const view = renderWithQueries(<ModulesSection />);
    await waitFor(() => expect(api.list).toHaveBeenCalled());
    expect(view.container).toBeEmptyDOMElement();
    view.unmount();
    items = [extension({ allowed: true }), extension({ key: "two", allowed: false })];
    renderWithQueries(<ModulesSection />);
    expect(await screen.findByText(/Example Module adds to Insights\. You turned on one part that is about you\./)).toBeInTheDocument();
    expect(screen.getByRole("link")).toHaveAttribute("href", "/insights/settings/modules");
  });
});

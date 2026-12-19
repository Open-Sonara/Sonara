import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { insightsPreferences, serverSettings } from "@/lib/insights/fixtures";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { offeredGroups, SERVER_GROUPS, serverProblems } from "@/lib/insights/settings";
import { InsightsSettingsPage } from "./settings-page";

let permissions = ["library.stream"];
const { api, server } = vi.hoisted(() => ({ api: { preferences: vi.fn(), savePreferences: vi.fn() }, server: { get: vi.fn(), save: vi.fn() } }));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/insights/w4/api", () => ({ extensionsApi: { list: async () => ({ items: [] }) } })); // its own tests: ../extensions
vi.mock("@/lib/insights/settings", async (original) => ({ ...(await original<typeof import("@/lib/insights/settings")>()), serverSettingsApi: server }));

function open() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return { client, ...render(<QueryClientProvider client={client}><InsightsSettingsPage /></QueryClientProvider>) };
}

beforeEach(() => {
  permissions = ["library.stream"];
  for (const fn of [...Object.values(api), ...Object.values(server)]) fn.mockReset();
  api.preferences.mockResolvedValue(insightsPreferences());
  api.savePreferences.mockImplementation(async (changes: object) => insightsPreferences(changes));
  server.get.mockResolvedValue(serverSettings());
  server.save.mockImplementation(async (value: object) => value);
});

describe("your preferences", () => {
  it("save only what changed", async () => {
    open();
    const form = await screen.findByTestId("insights-preferences");
    expect(screen.getByTestId("insights-pref-save")).toBeDisabled();
    expect(form).toHaveTextContent("Days are counted in Europe/Berlin.");
    expect(within(form).queryAllByText("Achievements").length > 0).toBe(insightsPageBuilt("achievements")); // only with its page
    await userEvent.click(within(form).getByRole("switch", { name: "Keep the name of the device" }));
    fireEvent.change(screen.getByTestId("insights-pref-gap"), { target: { value: "45" } });
    await userEvent.click(screen.getByTestId("insights-pref-save"));
    expect(api.savePreferences).toHaveBeenCalledWith({ device_names: false, session_gap_min: 45 });
    expect(screen.queryByTestId("insights-server-settings")).toBeNull();
    expect(server.get).not.toHaveBeenCalled();
  });

  it("refuse a number outside its range before asking the server", async () => {
    open();
    await screen.findByTestId("insights-preferences");
    fireEvent.change(screen.getByTestId("insights-pref-gap"), { target: { value: "2" } });
    await userEvent.click(screen.getByTestId("insights-pref-save"));
    expect(screen.getByText("Enter a whole number from 5 to 240.")).toBeInTheDocument();
    expect(api.savePreferences).not.toHaveBeenCalled();
  });

  it("are there while the server has Insights off", async () => {
    api.preferences.mockResolvedValue(insightsPreferences({ available: false, timezone: null }));
    open();
    expect(await screen.findByTestId("insights-server-off")).toBeInTheDocument();
    expect(screen.getByTestId("insights-preferences")).toHaveTextContent("Days are counted in UTC, because no time zone is set.");
  });

  it("say what turning Insights off stops and what goes on", async () => {
    open();
    const form = await screen.findByTestId("insights-preferences");
    await userEvent.click(within(form).getByText("What turning it off does and doesn’t do"));
    expect(form).toHaveTextContent("Scrobbling, Statistics, Rewind, Time Machine and Blend.");
    expect(form).toHaveTextContent("Recording your plays.");
    expect(form).not.toHaveTextContent(/email/i); // Sonara sends no emails
  });

  it("ask the menu again when Insights was turned off", async () => {
    const { client } = open();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    await userEvent.click(await screen.findByTestId("insights-pref-enabled"));
    await userEvent.click(screen.getByTestId("insights-pref-save"));
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ["workspace"] }));
    expect(api.savePreferences).toHaveBeenCalledWith({ enabled: false });
  });
});

describe("the server's settings", () => {
  beforeEach(() => {
    permissions = ["library.stream", "system.manage"];
  });

  it("offer what has an effect on this build, and save the whole group", async () => {
    open();
    const form = await screen.findByTestId("insights-server-settings");
    expect(within(form).getByTestId("insights-server-group-plays")).toBeInTheDocument();
    const offered = offeredGroups(insightsPageBuilt).map((g) => g.id);
    for (const { id } of SERVER_GROUPS) expect(Boolean(screen.queryByTestId(`insights-server-group-${id}`)), id).toBe(offered.includes(id));
    fireEvent.change(screen.getByTestId("insights-server-play_min_seconds"), { target: { value: "0" } });
    await userEvent.click(screen.getByTestId("insights-server-save"));
    expect(within(form).getByText("Enter a whole number from 1 to 600.")).toBeInTheDocument();
    expect(server.save).not.toHaveBeenCalled();
    fireEvent.change(screen.getByTestId("insights-server-play_min_seconds"), { target: { value: "20" } });
    await userEvent.click(screen.getByTestId("insights-server-save"));
    expect(server.save).toHaveBeenCalledWith(serverSettings({ play_min_seconds: 20 }));
  });

  it("show what the server refuses next to the field", async () => {
    server.save.mockRejectedValue(new ApiError({ status: 422, code: "validation_failed", message: "No.", details: { fields: { complete_percent: ["Too high here."] } } }));
    open();
    await screen.findByTestId("insights-server-settings");
    fireEvent.change(screen.getByTestId("insights-server-complete_percent"), { target: { value: "95" } });
    await userEvent.click(screen.getByTestId("insights-server-save"));
    expect(await screen.findByText("Too high here.")).toBeInTheDocument();
  });

  it("have words for every setting of the group, once", () => {
    const offered = offeredGroups(() => true).flatMap((g) => g.settings);
    const { retention, ...flat } = serverSettings();
    const own = Object.keys(flat).filter((key) => key !== "enabled"); // it has its own place above the groups
    expect(offered.filter((s) => s.type !== "keep").map((s) => s.key).sort()).toEqual(own.sort());
    expect(offered.filter((s) => s.type === "keep").map((s) => s.key).sort()).toEqual(Object.keys(retention).sort());
    expect(SERVER_GROUPS.every((g) => g.description.endsWith(".") && g.settings.every((s) => s.hint.endsWith(".")))).toBe(true);
    expect(offeredGroups(() => false).map((g) => g.id)).toEqual(["plays", "counting", "measuring"]);
  });

  it("know the server's ranges", () => {
    expect(serverProblems(serverSettings())).toEqual({});
    expect(Object.keys(serverProblems(serverSettings({ query_timeout_s: Number.NaN, retention: { ...serverSettings().retention, raw_plays: 30, exports: 0 } })))).toEqual(["query_timeout_s", "retention.raw_plays", "retention.exports"]);
  });
});

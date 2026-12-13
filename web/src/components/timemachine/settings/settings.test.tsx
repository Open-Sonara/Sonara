import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { TimeMachinePreferences } from "@/lib/timemachine/types";
import { TimeMachineDataSection } from "./privacy-section";
import { TimeMachineSettingsPage } from "./settings-page";

let permissions = ["library.stream"];
const { tm, server, exclusions, data } = vi.hoisted(() => ({
  tm: { preferences: vi.fn(), savePreferences: vi.fn(), jobs: vi.fn(), rebuild: vi.fn(), cancelJob: vi.fn() },
  server: { get: vi.fn(), save: vi.fn() },
  exclusions: { list: vi.fn(), create: vi.fn(), remove: vi.fn() },
  data: { remove: vi.fn() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/time-machine/settings" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions }, preferences: { timezone: "Europe/Berlin" } }) }));
vi.mock("@/lib/timemachine/api", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/api")>();
  return { ...actual, timeMachineApi: { ...actual.timeMachineApi, ...tm } };
});
vi.mock("@/lib/timemachine/settings", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/settings")>();
  return { ...actual, serverSettingsApi: server, exclusionsApi: exclusions, timeMachineDataApi: data };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const prefs: TimeMachinePreferences = {
  enabled: true,
  automated: true,
  notifications: false,
  notify_hour: 9,
  quiet_hours: { enabled: false, start: "22:00", end: "08:00" },
  on_this_day_window: 3,
  session_gap_min: 30,
  hemisphere: "north",
  week_starts: "monday",
  era_window: "quarter",
  substitution: { mode: "equivalent", unavailable: "reference" },
  forgotten: { min_plays: 10, min_days_since: 365, max_recent_plays: 0, recent_days: 180, min_affinity: 0, periods: [] },
};

beforeEach(() => {
  permissions = ["library.stream"];
  for (const fn of [...Object.values(tm), ...Object.values(server), ...Object.values(exclusions), data.remove]) fn.mockReset();
  tm.preferences.mockResolvedValue(prefs);
  tm.jobs.mockResolvedValue({ items: [{ id: "j1", kind: "aggregate", status: "running", origin: "user", step: null, waiting_for: null, progress: { months: 4 }, params: {}, result: {}, error: null, attempts: 1, next_attempt_at: null, cancel_requested: false, created_at: "2026-12-13T08:00:00Z", started_at: null, finished_at: null }], next_cursor: null });
});

describe("Time Machine settings", () => {
  it("saves only what changed, with notifications off until turned on", async () => {
    tm.savePreferences.mockImplementation(async (changes: Partial<TimeMachinePreferences>) => ({ ...prefs, ...changes }));
    const user = userEvent.setup();
    wrap(<TimeMachineSettingsPage />);
    const form = await screen.findByTestId("tm-preferences");
    expect(within(form).getByText(/Europe\/Berlin/)).toBeInTheDocument();
    expect(screen.getByTestId("tm-pref-notifications")).toHaveAttribute("aria-checked", "false");
    expect(screen.getByTestId("tm-pref-save")).toBeDisabled();
    await user.click(screen.getByTestId("tm-pref-notifications"));
    fireEvent.change(screen.getByTestId("tm-pref-gap"), { target: { value: "45" } });
    await user.click(screen.getByTestId("tm-pref-save"));
    await waitFor(() => expect(tm.savePreferences).toHaveBeenCalledWith({ notifications: true, session_gap_min: 45 }));
  });

  it("refuses values outside the ranges", async () => {
    const user = userEvent.setup();
    wrap(<TimeMachineSettingsPage />);
    await screen.findByTestId("tm-preferences");
    fireEvent.change(screen.getByTestId("tm-pref-gap"), { target: { value: "2" } });
    await user.click(screen.getByTestId("tm-pref-save"));
    expect(await screen.findByText("Enter a whole number from 5 to 240.")).toBeInTheDocument();
    expect(tm.savePreferences).not.toHaveBeenCalled();
  });

  it("counts again and lists Time Machine's work with stop", async () => {
    tm.rebuild.mockResolvedValue({ job: { id: "j2" } });
    tm.cancelJob.mockResolvedValue({});
    const user = userEvent.setup();
    wrap(<TimeMachineSettingsPage />);
    const job = await screen.findByTestId("tm-job");
    expect(job).toHaveTextContent("Running · 4 months counted");
    await user.click(within(job).getByRole("button", { name: "Stop counting your listening history" }));
    await waitFor(() => expect(tm.cancelJob).toHaveBeenCalledWith("j1"));
    await user.click(screen.getByTestId("tm-count-again"));
    await waitFor(() => expect(tm.rebuild).toHaveBeenCalled());
  });

  it("gives administrators the server's settings, even while Time Machine is off for the server", async () => {
    permissions = ["library.stream", "system.manage"];
    tm.jobs.mockRejectedValue(new ApiError({ status: 409, code: "timemachine_disabled", message: "off", details: { reason: "server" } }));
    server.get.mockResolvedValue({ enabled: false, max_concurrent_jobs: 1, allow_sharing: true });
    server.save.mockImplementation(async (v: unknown) => v);
    const user = userEvent.setup();
    wrap(<TimeMachineSettingsPage />);
    const section = await screen.findByTestId("tm-server-settings");
    await user.click(within(section).getByTestId("tm-server-enabled"));
    await user.click(within(section).getByTestId("tm-server-save"));
    await waitFor(() => expect(server.save).toHaveBeenCalledWith({ enabled: true, max_concurrent_jobs: 1, allow_sharing: true }));
    expect(screen.queryByTestId("tm-work")).toBeNull();
  });
});

describe("Time Machine data (privacy)", () => {
  it("lists exclusions, leaves out dates and deletes everything after confirming", async () => {
    exclusions.list.mockResolvedValue({ items: [{ id: "x1", kind: "artist", reason: "excluded", target_id: "a1", key: null, start: null, end: null, label: "Band", status: "available", created_at: "2026-01-02T00:00:00Z" }] });
    exclusions.create.mockResolvedValue({});
    exclusions.remove.mockResolvedValue(undefined);
    data.remove.mockResolvedValue({ job: { id: "d1" } });
    const user = userEvent.setup();
    wrap(<TimeMachineDataSection />);
    const item = await screen.findByTestId("tm-exclusion");
    expect(item).toHaveTextContent("Band");
    await user.click(within(item).getByRole("button", { name: "Bring back Band" }));
    await waitFor(() => expect(exclusions.remove).toHaveBeenCalledWith("x1"));
    await user.type(screen.getByTestId("tm-exclusion-start"), "2015-13");
    await user.click(screen.getByTestId("tm-exclusion-add"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enter a year (2015), a month (2015-09) or a day (2015-09-01).");
    await user.clear(screen.getByTestId("tm-exclusion-start"));
    await user.type(screen.getByTestId("tm-exclusion-start"), "2015-09");
    await user.click(screen.getByTestId("tm-exclusion-add"));
    await waitFor(() => expect(exclusions.create).toHaveBeenCalledWith({ kind: "range", start: "2015-09", end: "2015-09" }));
    await user.click(screen.getByTestId("tm-delete-data"));
    await user.click(await screen.findByRole("button", { name: "Delete Time Machine data" }));
    await waitFor(() => expect(data.remove).toHaveBeenCalled());
  });

  it("keeps exclusions while Time Machine is off, and still deletes", async () => {
    exclusions.list.mockRejectedValue(new ApiError({ status: 409, code: "timemachine_disabled", message: "off", details: { reason: "person" } }));
    wrap(<TimeMachineDataSection />);
    expect(await screen.findByText(/Time Machine is off, so what you keep out of it can’t be changed now/)).toBeInTheDocument();
    expect(screen.getByTestId("tm-delete-data")).toBeEnabled();
  });
});

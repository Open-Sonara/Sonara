import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Allowance, ProtectiveAction } from "@/lib/storage/protection";
import { AllowancesPage } from "./allowances-page";
import { ProtectionPage } from "./protection-page";

const api = vi.hoisted(() => ({
  allowances: vi.fn(),
  createAllowance: vi.fn(),
  updateAllowance: vi.fn(),
  deleteAllowance: vi.fn(),
  usage: vi.fn(),
  grant: vi.fn(),
  status: vi.fn(),
  actions: vi.fn(),
  takeAction: vi.fn(),
  liftAction: vi.fn(),
  extendAction: vi.fn(),
  streams: vi.fn(),
}));
const settings = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
const users = vi.hoisted(() => ({ list: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/storage/protection", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/storage/protection")>()), protectionApi: api }));
vi.mock("@/lib/api/endpoints", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/api/endpoints")>()), settingsApi: settings, usersApi: users }));

const PROTECTION_SETTINGS = {
  stream_requests_per_minute: 0,
  signed_urls_per_minute: 0,
  stream_lease_s: 90,
  proxy_open_range_cap_mb: 0,
  proxy_min_read_kb: 0,
  reservation_step_kb: 1024,
  detection_enabled: false,
  detection_window_minutes: 15,
  detection_persistence: 2,
  detection_score: 2,
  household_devices: 4,
  thresholds: { transfer_mb: 4096, distinct_tracks: 300, full_downloads: 150, parallel_streams: 6, signed_urls: 300, requests: 5000, sessions: 8, seeks: 1500 },
  responses: ["notify"],
  response_minutes: 60,
  reduced_streams: 1,
};

function allowance(over: Partial<Allowance> = {}): Allowance {
  return {
    id: "a1",
    name: "Family",
    enabled: true,
    scope: "installation",
    scope_id: null,
    media_type: null,
    per_user: true,
    traffic_class: "interactive",
    deliveries: "cloud",
    period: "month",
    transfer_bytes: 50 * 1024 ** 3,
    emergency_bytes: null,
    requests_per_minute: null,
    requests_per_period: null,
    max_streams: 2,
    max_rate_kbps: null,
    low_percent: 20,
    reduced_quality: "data_saver",
    actions: ["prefer_local", "require_approval"],
    notes: null,
    scope_label: "Everyone",
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
    approvals_waiting: 1,
    usage: [
      {
        allowance_id: "a1",
        name: "Family",
        scope: "installation",
        scope_id: null,
        subject: "user:u1",
        user: { id: "u1", username: "alex", display_name: "Alex" },
        period: "month",
        period_start: "2026-12-01",
        resets_at: "2027-01-01",
        limit_bytes: 50 * 1024 ** 3,
        granted_bytes: 0,
        used_bytes: 50 * 1024 ** 3,
        remaining_bytes: 0,
        requests: 120,
        request_limit: null,
        emergency_bytes: null,
        exhausted: true,
        live: true,
        approval_requested_at: "2026-12-20T10:00:00Z",
      },
    ],
    ...over,
  };
}

function action(over: Partial<ProtectiveAction> = {}): ProtectiveAction {
  return {
    id: "p1",
    user: { id: "u1", username: "alex", display_name: "Alex" },
    action: "disable_prefetch",
    label: "Turn off prefetching",
    value: null,
    until: new Date(Date.now() + 3_600_000).toISOString(),
    reason: "Unusual streaming in 2 windows of 15 minutes in a row: requests, distinct tracks.",
    source: "detector",
    details: {},
    created_at: new Date().toISOString(),
    lifted_at: null,
    active: true,
    ...over,
  };
}

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  for (const fn of [...Object.values(api), ...Object.values(settings), users.list, toasts.success, toasts.error]) fn.mockReset();
  settings.get.mockResolvedValue(PROTECTION_SETTINGS);
  users.list.mockResolvedValue({ items: [{ id: "u1", username: "alex", display_name: "Alex" }], next_cursor: null });
});

describe("allowances", () => {
  it("says nothing is limited without allowances", async () => {
    api.allowances.mockResolvedValue({ items: [] });
    wrap(<AllowancesPage />);
    expect(await screen.findByText("No allowances")).toBeInTheDocument();
    expect(screen.getByText(/a signed link works for anyone who has it until it expires/i)).toBeInTheDocument();
  });

  it("lists allowances with what happens when they run out, their use, and approvals waiting", async () => {
    const user = userEvent.setup();
    api.allowances.mockResolvedValue({ items: [allowance()] });
    api.grant.mockResolvedValue({});
    wrap(<AllowancesPage />);
    const card = await screen.findByTestId("allowance");
    expect(card).toHaveTextContent("Family");
    expect(card).toHaveTextContent("1 waiting for approval");
    expect(card).toHaveTextContent("50.0 GB a month · 2 streams at once");
    expect(card).toHaveTextContent("When it runs out: Play a copy on this server → Ask an administrator");
    const counter = within(card).getByTestId("allowance-counter");
    expect(counter).toHaveTextContent("Alex");
    expect(counter).toHaveTextContent("Used up");
    await user.click(within(counter).getByRole("button", { name: "Grant more" }));
    await user.click(await screen.findByRole("button", { name: "Grant" }));
    await waitFor(() => expect(api.grant).toHaveBeenCalledWith("a1", { subject: "user:u1", bytes: 1024 ** 3 }));
  });

  it("adds an allowance with an ordered list of actions", async () => {
    const user = userEvent.setup();
    api.allowances.mockResolvedValue({ items: [] });
    api.createAllowance.mockResolvedValue(allowance({ name: "Guests" }));
    wrap(<AllowancesPage />);
    await user.click(await screen.findByRole("button", { name: "New allowance" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Add allowance" }));
    expect(within(dialog).getByText("Give the allowance a name.")).toBeInTheDocument();
    expect(within(dialog).getByText("Set at least one limit.")).toBeInTheDocument();
    await user.type(within(dialog).getByLabelText("Name"), "Guests");
    await user.type(within(dialog).getByLabelText(/^Transfer/), "10");
    const actions = within(dialog).getByTestId("exhaustion-actions");
    expect(within(actions).getAllByRole("listitem").map((li) => li.textContent)).toEqual([expect.stringContaining("Play a copy on this server"), expect.stringContaining("Turn off prefetching")]);
    await user.click(within(dialog).getByRole("button", { name: "Move “Turn off prefetching” up" }));
    await user.click(within(dialog).getByRole("button", { name: "Add allowance" }));
    await waitFor(() => expect(api.createAllowance).toHaveBeenCalled());
    expect(api.createAllowance.mock.calls[0][0]).toMatchObject({ name: "Guests", scope: "installation", per_user: true, transfer_bytes: 10 * 1024 ** 3, actions: ["disable_prefetch", "prefer_local"], deliveries: "cloud" });
  });
});

describe("usage protection", () => {
  it("says when nothing is limited and how each location is enforced", async () => {
    api.status.mockResolvedValue({
      active: false,
      detection_enabled: false,
      cloud_suspended: false,
      budget_suspended: false,
      locations: [
        { id: "l1", name: "R2", local: false, streaming_mode: "direct", paid_fallback: false, enforcement: "estimated" },
        { id: "l2", name: "Main", local: true, streaming_mode: "proxied", paid_fallback: false, enforcement: "strict" },
      ],
      active_streams: 0,
      remote_streams: 0,
      flagged: [],
      allowances: 0,
      actions_in_force: 0,
    });
    api.actions.mockResolvedValue({ items: [] });
    wrap(<ProtectionPage />);
    const status = await screen.findByTestId("protection-status");
    expect(status).toHaveTextContent("Nothing is limited");
    const modes = within(status).getByTestId("location-enforcement");
    expect(modes).toHaveTextContent("R2Estimated");
    expect(modes).toHaveTextContent("can’t be made single-use or revoked early");
    expect(modes).toHaveTextContent("On this server: counted exactly.");
    expect(await screen.findByText("No actions in force")).toBeInTheDocument();
  });

  it("lifts and extends protective actions, and takes new ones", async () => {
    const user = userEvent.setup();
    api.status.mockResolvedValue({ active: true, detection_enabled: true, cloud_suspended: false, budget_suspended: false, locations: [], active_streams: 1, remote_streams: 0, flagged: [], allowances: 0, actions_in_force: 1 });
    api.actions.mockResolvedValue({ items: [action()] });
    api.liftAction.mockResolvedValue(action({ active: false }));
    api.extendAction.mockResolvedValue(action());
    api.takeAction.mockResolvedValue(action({ action: "suspend_cloud", label: "Suspend cloud playback", user: null }));
    wrap(<ProtectionPage />);
    const row = await screen.findByTestId("protective-action");
    expect(row).toHaveTextContent("Turn off prefetching");
    expect(row).toHaveTextContent("Detection");
    await user.click(within(row).getByRole("button", { name: "Lift" }));
    await waitFor(() => expect(api.liftAction).toHaveBeenCalledWith("p1"));
    await user.click(within(row).getByRole("button", { name: "Extend" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Extend" }));
    await waitFor(() => expect(api.extendAction).toHaveBeenCalledWith("p1", 60));
  });

  it("refuses detection settings that would act on one event", async () => {
    const { validateProtection } = await import("./protection-page");
    expect(validateProtection({ ...PROTECTION_SETTINGS, detection_persistence: 1, detection_score: 1 } as never).detection_persistence).toContain("Never act on one event");
    expect(validateProtection(PROTECTION_SETTINGS as never)).toEqual({});
    expect(validateProtection({ ...PROTECTION_SETTINGS, stream_lease_s: 10 } as never).stream_lease_s).toBeTruthy();
  });
});

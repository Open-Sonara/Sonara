import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { BackgroundStatus, StorageBackgroundSettings } from "@/lib/storage/types";
import { TransfersPage } from "./transfers-page";

const api = vi.hoisted(() => ({ background: vi.fn(), pauseBackground: vi.fn(), resumeBackground: vi.fn() }));
const settings = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => "/settings/storage/transfers" }));
vi.mock("@/lib/storage/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/storage/api")>()), storageApi: api }));
vi.mock("@/lib/api/endpoints", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/api/endpoints")>()), settingsApi: settings }));

const LIMITS = { mbps: null, max_jobs: null, window_start: null, window_end: null, pause_during_remote_streams: false };
const SETTINGS: StorageBackgroundSettings = { enabled: false, timezone: "UTC", total_mbps: null, kinds: {} };

function status(over: Partial<BackgroundStatus> = {}): BackgroundStatus {
  return {
    enabled: false,
    timezone: "UTC",
    total_mbps: null,
    kinds: [
      { kind: "replication", label: "Library replication", options: ["mbps", "max_jobs", "window", "pause_streams"], limits: LIMITS, blocked: null, in_window: true },
      { kind: "scanning", label: "Remote library scanning", options: ["mbps", "window", "pause_streams"], limits: LIMITS, blocked: "Waiting: background transfers are paused (maintenance).", in_window: true },
    ],
    pauses: [{ kind: "scanning", until: null, reason: "maintenance", at: "2026-12-01T10:00:00Z" }],
    remote_streams: null,
    waiting_jobs: 2,
    next_billing_period: "2027-01-01T00:00:00+00:00",
    ...over,
  };
}

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe("Background transfers page", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.background.mockResolvedValue(status());
    settings.get.mockResolvedValue(SETTINGS);
    settings.put.mockImplementation(async (_group: string, body: StorageBackgroundSettings) => body);
    api.resumeBackground.mockResolvedValue({ resumed: 1 });
    api.pauseBackground.mockResolvedValue(status());
  });

  it("shows what may run, pauses and the settings, off by default", async () => {
    render(wrap(<TransfersPage />));
    const now = await screen.findByTestId("transfers-status");
    expect(within(now).getByText(/Not tracked on this server/)).toBeInTheDocument();
    expect(within(now).getByText("2")).toBeInTheDocument();
    expect(within(now).getByText("background transfers are paused (maintenance).")).toBeInTheDocument();
    const form = await screen.findByTestId("transfers-settings");
    expect(within(form).getByRole("switch", { name: "Limit background transfers" })).not.toBeChecked();
    // remote streams aren't tracked here: the setting says it has no effect yet
    expect(within(screen.getByTestId("transfer-kind-replication")).getByText(/doesn’t track active remote streams/)).toBeInTheDocument();
    // only replication and migration have "jobs at once"
    expect(within(screen.getByTestId("transfer-kind-replication")).getByLabelText(/Jobs at once/)).toBeInTheDocument();
    expect(within(screen.getByTestId("transfer-kind-scanning")).queryByLabelText(/Jobs at once/)).toBeNull();
  });

  it("resumes a pause and saves limits", async () => {
    const user = userEvent.setup();
    render(wrap(<TransfersPage />));
    await user.click(await screen.findByRole("button", { name: "Resume" }));
    await waitFor(() => expect(api.resumeBackground).toHaveBeenCalledWith({ kinds: ["scanning"] }));
    const form = await screen.findByTestId("transfers-settings");
    await user.click(within(form).getByRole("switch", { name: "Limit background transfers" }));
    const replication = screen.getByTestId("transfer-kind-replication");
    await user.type(within(replication).getByLabelText(/Bandwidth/), "10");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(settings.put).toHaveBeenCalled());
    const saved = settings.put.mock.calls[0][1] as StorageBackgroundSettings;
    expect(saved.enabled).toBe(true);
    expect(saved.kinds.replication?.mbps).toBe(10);
  });

  it("refuses a window with one end", async () => {
    const user = userEvent.setup();
    render(wrap(<TransfersPage />));
    const replication = await screen.findByTestId("transfer-kind-replication");
    const start = within(replication).getByLabelText(/Runs from/);
    await user.type(start, "22:00");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await within(replication).findByText("Set both the start and the end, or neither.")).toBeInTheDocument();
    expect(settings.put).not.toHaveBeenCalled();
  });
});

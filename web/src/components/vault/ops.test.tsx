import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { vaultKeys } from "@/lib/vault/api";
import { essentialPolicy } from "@/components/setup/complete-step";
import { jobControls, JobsPage } from "./jobs";
import { nextRun, VaultOverview } from "./overview";
import { canDownloadArchive, coverageText, RecoveryPointPage } from "./point-detail";
import { VaultShell } from "./vault-shell";
import { alert, apiError, AT, fake, health, IDS, job, overview, point, policy, scheduleItem } from "./test-fixtures";

let permissions: string[] = ["vault.use"];
let demo: string | null = null;
let pathname = "/vault";
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), message: vi.fn() }));
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({ useRouter: () => router, useSearchParams: () => new URLSearchParams(), usePathname: () => pathname, useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: IDS.me, username: "zoey", permissions }), useAuth: () => ({ user: { id: IDS.me, username: "zoey", permissions }, features: {} }) }));
vi.mock("@/lib/auth/use-demo", () => ({ useDemoRestriction: () => demo }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { fakeClient } = await import("./test-fixtures");
  return { ...actual, ...fakeClient() };
});

let client: QueryClient;
function wrap(children: ReactNode) {
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const MANAGER = ["vault.use", "vault.restore", "vault.manage"];

beforeEach(() => {
  permissions = ["vault.use"];
  demo = null;
  pathname = "/vault";
  fake.reset();
  vi.clearAllMocks();
});

describe("Vault shell", () => {
  it("lists only the sections a person may open, grouped", () => {
    permissions = ["vault.use"];
    pathname = "/vault/jobs";
    wrap(<VaultShell>page</VaultShell>);
    const nav = screen.getByRole("navigation", { name: "Vault" });
    const links = within(nav).getAllByRole("link").map((a) => a.getAttribute("href"));
    // W2's recovery pages appear here too once they're built; the manager-only pages never do
    for (const href of ["/vault/jobs", "/vault/operations", "/vault/settings"]) expect(links).toContain(href);
    for (const href of ["/vault", "/vault/points", "/vault/policies", "/vault/destinations", "/vault/health", "/vault/usage", "/vault/reports"]) expect(links).not.toContain(href);
    expect(within(nav).getAllByRole("link", { name: "Active jobs" })[0]).toHaveAttribute("aria-current", "page");
    expect(screen.getByText("page")).toBeInTheDocument();
  });

  it("shows every operations page to someone who manages backups", () => {
    permissions = MANAGER;
    wrap(<VaultShell>page</VaultShell>);
    const nav = screen.getByRole("navigation", { name: "Vault" });
    for (const name of ["Overview", "Recovery points", "Policies", "Destinations", "Scheduled backups", "Protection health", "Storage usage", "Reports", "Settings"])
      expect(within(nav).getAllByRole("link", { name }).length).toBeGreaterThan(0);
    expect(within(nav).getAllByRole("link", { name: "Overview" })[0]).toHaveAttribute("aria-current", "page");
  });

  it("explains when Vault isn’t available", () => {
    permissions = [];
    const { unmount } = wrap(<VaultShell>page</VaultShell>);
    expect(screen.getByText("Vault isn’t available for your account")).toBeInTheDocument();
    expect(screen.queryByText("page")).not.toBeInTheDocument();
    unmount();
    permissions = MANAGER;
    demo = "Sonara Vault isn’t available in the demo.";
    wrap(<VaultShell>page</VaultShell>);
    expect(screen.getByText("Vault isn’t available in the demo")).toBeInTheDocument();
  });
});

describe("Overview", () => {
  function routes(over: Parameters<typeof overview>[0] = {}) {
    fake.on("GET", "/vault/overview", overview(over));
    fake.on("GET", "/vault/health", health());
    fake.on("GET", "/vault/schedule", { items: [scheduleItem()] });
    fake.on("GET", "/vault/policies", { items: [policy()] });
    fake.on("GET", "/vault/jobs", { items: [], next_cursor: null });
  }

  it("sends people who don’t manage backups to the first section they may open", () => {
    permissions = ["vault.use"];
    wrap(<VaultOverview />);
    expect(router.replace).toHaveBeenCalledWith("/vault/jobs");
    expect(fake.calls).toHaveLength(0);
  });

  it("says plainly when nothing is backed up yet, without invented numbers", async () => {
    permissions = MANAGER;
    routes();
    wrap(<VaultOverview />);
    const last = await screen.findByTestId("overview-last-backup");
    expect(last).toHaveTextContent("None yet");
    expect(screen.getByText("No open alerts.")).toBeInTheDocument();
    expect(screen.getByText("No prices set")).toBeInTheDocument();
    expect(await screen.findByText("Nothing is running.")).toBeInTheDocument();
    expect(screen.getByText(/isn’t assessed as one/)).toBeInTheDocument();
    expect(screen.getByText(/No turned-on policy has a 3-2-1 target/)).toBeInTheDocument();
    expect(await screen.findByText("Not in this backup")).toBeInTheDocument();
  });

  it("shows alerts with where to act, the last point and the next run in its time zone", async () => {
    permissions = MANAGER;
    routes({
      last_successful_backup: { id: IDS.point, kind: "full", status: "complete", policy_id: IDS.policy, created_at: AT, completed_at: AT, verification: "uploaded", verified_at: null },
      warnings: { by_severity: { critical: 1 }, alerts: [alert()] },
      encryption: { keys_active: 1, keys_retired: 0, keys: [], destinations_encrypted: 1, destinations_total: 2, without_recovery_path: 1 },
    });
    wrap(<VaultOverview />);
    const alerts = await screen.findByTestId("vault-alerts");
    expect(within(alerts).getByText("Backup failed")).toBeInTheDocument();
    expect(within(alerts).getByRole("link", { name: "Open the policy" })).toHaveAttribute("href", `/vault/policies/${IDS.policy}`);
    expect(within(screen.getByTestId("overview-last-backup")).getByRole("link")).toHaveAttribute("href", `/vault/points/${IDS.point}`);
    expect(screen.getByText(/Stored, not verified/)).toBeInTheDocument();
    expect(await screen.findByText("Nightly · UTC")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "1: export a recovery kit" })).toHaveAttribute("href", "/vault/settings#keys");
  });

  it("keeps the page when one part fails, and says which", async () => {
    permissions = MANAGER;
    routes();
    fake.on("GET", "/vault/health", () => {
      throw apiError(500, "internal", "Boom");
    });
    fake.on("GET", "/vault/schedule", () => {
      throw apiError(500, "internal", "Boom");
    });
    wrap(<VaultOverview />);
    expect(await screen.findByText("Couldn’t load protection by kind of data")).toBeInTheDocument();
    expect(await screen.findByText("Not known")).toBeInTheDocument();
    expect(screen.getByTestId("overview-last-backup")).toBeInTheDocument();
  });

  it("finds the next run among turned-on, reviewed policies", () => {
    expect(nextRun([])).toBeNull();
    const later = scheduleItem({ policy_name: "B", next_runs: ["2026-12-13T03:00:00Z"] });
    const off = scheduleItem({ policy_name: "Off", enabled: false, next_runs: ["2026-12-11T00:00:00Z"] });
    const review = scheduleItem({ policy_name: "Review", needs_review: true, next_runs: ["2026-12-11T00:00:00Z"] });
    expect(nextRun([later, off, review, scheduleItem()])?.item.policy_name).toBe("Nightly");
  });

  it("opens Back up now with the policies and a preview", async () => {
    permissions = MANAGER;
    routes();
    fake.on("POST", "/vault/backups/preview", { kind: "full", planned_kind: "full", full_reason: null, policy_id: IDS.policy, categories: ["database"], database: { bytes: 1024, tables: 3 }, configuration: true, media: {}, excluded_roots: [], assets: 0, bytes: 1024, destinations: [], warnings: [], estimate: true });
    fake.on("POST", "/vault/backups", { job: job() });
    wrap(<VaultOverview />);
    const user = userEvent.setup();
    await waitFor(() => expect(screen.getByTestId("backup-now")).toBeEnabled());
    await user.click(screen.getByTestId("backup-now"));
    const start = await screen.findByTestId("backup-start");
    await waitFor(() => expect(fake.sent("POST", "/vault/backups/preview")).toHaveLength(1));
    await user.click(start);
    await waitFor(() => expect(fake.sent("POST", "/vault/backups")).toHaveLength(1));
    expect(fake.sent("POST", "/vault/backups")[0].body).toMatchObject({ policy_id: IDS.policy });
  });
});

describe("Active jobs", () => {
  it("offers only the controls the server allows", () => {
    expect(jobControls({ status: "running", cancel_requested: false, pause_requested: false })).toEqual({ cancel: true, pause: true, resume: false });
    expect(jobControls({ status: "paused", cancel_requested: false, pause_requested: false })).toEqual({ cancel: true, pause: false, resume: true });
    expect(jobControls({ status: "running", cancel_requested: true, pause_requested: false })).toEqual({ cancel: false, pause: false, resume: false });
    expect(jobControls({ status: "completed", cancel_requested: false, pause_requested: false })).toEqual({ cancel: false, pause: false, resume: false });
  });

  it("says why a job waits and follows its live progress", async () => {
    permissions = MANAGER;
    const waiting = job({ id: IDS.job2, kind: "rotate_key", status: "waiting", waiting_for: "key_not_exported", result: { waiting_detail: "The new key needs a recovery copy." } });
    fake.on("GET", "/vault/jobs", (_: unknown, query?: Record<string, unknown>) => (query?.active ? { items: [job({ progress: { assets_total: 10, assets_done: 2 } }), waiting], next_cursor: null } : { items: [], next_cursor: null }));
    wrap(<JobsPage />);
    const active = await screen.findByTestId("vault-active-jobs");
    expect(within(active).getAllByTestId("vault-job")).toHaveLength(2);
    expect(within(active).getByText("The new key needs a recovery copy.")).toBeInTheDocument();
    expect(within(active).getByRole("progressbar")).toHaveAccessibleName("Backup: 20% of the files handled");
    // a vault.job event refreshes the job's own query
    client.setQueryData(vaultKeys.job(IDS.job), job({ progress: { assets_total: 10, assets_done: 5 } }));
    await waitFor(() => expect(within(active).getByRole("progressbar")).toHaveAccessibleName("Backup: 50% of the files handled"));
    expect(await screen.findByText("No jobs match.")).toBeInTheDocument();
  });

  it("cancels after asking", async () => {
    permissions = ["vault.use"];
    let current = job();
    fake.on("GET", "/vault/jobs", () => ({ items: [current], next_cursor: null }));
    fake.on("POST", `/vault/jobs/${IDS.job}/cancel`, () => (current = job({ cancel_requested: true })));
    wrap(<JobsPage />);
    const user = userEvent.setup();
    const cards = await screen.findAllByTestId("vault-job");
    await user.click(within(cards[0]).getByRole("button", { name: "Cancel the backup job" }));
    await user.click(await screen.findByRole("button", { name: "Cancel job" }));
    await waitFor(() => expect(fake.sent("POST", `/vault/jobs/${IDS.job}/cancel`)).toHaveLength(1));
    expect(await screen.findAllByText("Cancelling")).not.toHaveLength(0);
  });

  it("shows an empty state and errors", async () => {
    fake.on("GET", "/vault/jobs", (_: unknown, query?: Record<string, unknown>) => {
      if (query?.active) return { items: [], next_cursor: null };
      throw apiError(500, "internal", "Boom");
    });
    wrap(<JobsPage />);
    expect(await screen.findByText("Nothing is running")).toBeInTheDocument();
    expect(await screen.findByText("Couldn’t load the jobs")).toBeInTheDocument();
  });
});

describe("Recovery point", () => {
  it("needs vault.restore", () => {
    permissions = ["vault.use"];
    wrap(<RecoveryPointPage id={IDS.point} />);
    expect(screen.getByText("You don’t have access to this page")).toBeInTheDocument();
  });

  it("shows partial coverage as partial, with what is missing", async () => {
    permissions = ["vault.use", "vault.restore"];
    fake.on("GET", `/vault/recovery-points/${IDS.point}`, point({ copies: null }));
    wrap(<RecoveryPointPage id={IDS.point} />);
    const coverage = await screen.findByTestId("point-coverage");
    expect(within(coverage).getByText("Partial")).toBeInTheDocument();
    expect(within(coverage).getByText("98 files, 2 missing")).toBeInTheDocument();
    expect(screen.getByText("Not a whole-server backup")).toBeInTheDocument();
    // without vault.manage: no copies, pin, verify or retention, and nothing is fetched for them
    expect(screen.queryByTestId("point-pin")).not.toBeInTheDocument();
    expect(screen.queryByTestId("point-copies")).not.toBeInTheDocument();
    expect(fake.calls.map((c) => c.path)).toEqual([`/vault/recovery-points/${IDS.point}`]);
  });

  it("pins, verifies and explains why retention keeps it", async () => {
    permissions = MANAGER;
    fake.on("GET", `/vault/recovery-points/${IDS.point}`, point());
    fake.on("GET", "/vault/verifications", { items: [], next_cursor: null });
    fake.on("POST", "/vault/retention/preview", { summary: { points: 1, keep: 1, remove: 0, waiting_for_lock: 0 }, points: [{ point_id: IDS.point, policy_id: IDS.policy, policy_name: "Nightly", from_deleted_policy: false, group: "", kind: "full", status: "complete", created_at: AT, verification: "uploaded", pinned: false, keep: true, reasons: ["daily"], labels: ["Daily point (1 of 7)"], blockers: [], expires_at: null, removable: false }] });
    fake.on("POST", `/vault/recovery-points/${IDS.point}/pin`, point({ pinned: true }));
    fake.on("POST", `/vault/recovery-points/${IDS.point}/verify`, { job: job({ kind: "verify" }) });
    wrap(<RecoveryPointPage id={IDS.point} />);
    expect(within(await screen.findByTestId("point-keep-reasons")).getByText("Daily point (1 of 7)")).toBeInTheDocument();
    expect(within(screen.getByTestId("point-copies")).getByText("Not encrypted")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("point-pin"));
    await waitFor(() => expect(fake.sent("POST", `/vault/recovery-points/${IDS.point}/pin`)).toHaveLength(1));
    expect(toasts.success).toHaveBeenCalledWith("Pinned: retention keeps this point until you unpin it.");
    await user.click(screen.getByTestId("point-verify"));
    await user.click(await screen.findByTestId("point-verify-start"));
    await waitFor(() => expect(fake.sent("POST", `/vault/recovery-points/${IDS.point}/verify`)).toHaveLength(1));
  });

  it("offers the archive download and delete only where the server allows them", async () => {
    expect(canDownloadArchive(point({ legacy: true, copies: [] }))).toBe(true);
    expect(canDownloadArchive(point())).toBe(true);
    expect(canDownloadArchive(point({ copies: point().copies!.map((c) => ({ ...c, encrypted: true })) }))).toBe(false);
    expect(canDownloadArchive(point({ categories: ["audio"] }))).toBe(false);
    expect(coverageText({ state: "excluded", reason: "remote_unencrypted" })).not.toBe("");

    permissions = [...MANAGER, "system.manage"];
    fake.on("GET", `/vault/recovery-points/${IDS.point}`, point({ legacy: true, kind: "legacy", policy_name: null, coverage: {} }));
    fake.on("GET", "/vault/verifications", { items: [], next_cursor: null });
    fake.on("POST", "/vault/retention/preview", { summary: { points: 0, keep: 0, remove: 0, waiting_for_lock: 0 }, points: [] });
    fake.on("DELETE", `/admin/backups/${IDS.point}`, () => {
      throw apiError(409, "conflict", "Recovery points are removed by their policy's retention or in Sonara Vault.", { reason: "vault_point" });
    });
    wrap(<RecoveryPointPage id={IDS.point} />);
    expect(await screen.findByTestId("backup-download")).toHaveAttribute("href", `/api/v1/admin/backups/${IDS.point}/download`);
    expect(screen.getByText(/it’s an earlier database backup/)).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("point-delete"));
    await user.click(await screen.findByRole("button", { name: "Delete backup" }));
    await waitFor(() => expect(toasts.error).toHaveBeenCalledWith("This is a Vault recovery point: retention removes it, not a delete."));
    expect(router.push).not.toHaveBeenCalled();
  });
});

describe("setup summary", () => {
  it("names the oldest Essential Protection policy", () => {
    const a = { profile_key: "essential_protection", created_at: "2026-12-02T00:00:00Z", name: "Later" };
    const b = { profile_key: "essential_protection", created_at: "2026-12-01T00:00:00Z", name: "First" };
    expect(essentialPolicy([{ profile_key: null, created_at: AT, name: "Mine" }, a, b])?.name).toBe("First");
    expect(essentialPolicy([])).toBeNull();
  });
});

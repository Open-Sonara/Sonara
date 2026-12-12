import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { VaultComparisonView } from "@/components/migration/parts/vault";
import type { JobView } from "@/lib/migration/types";
import { RecoveryModeBanner, RecoveryModePage } from "./recovery-mode";
import { RestoreTests } from "./restore-tests";
import { AT, binFake, conflict } from "./recycle-fixtures";
import { pointListItem, R_IDS, recoveryMode, restoreTest } from "./restore-fixtures";

let permissions: string[] = ["vault.use", "vault.restore", "vault.manage"];

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/vault", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: R_IDS.me, permissions }), useAuth: () => ({ user: { id: R_IDS.me, permissions } }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { binClient } = await import("./recycle-fixtures");
  return { ...actual, ...binClient() };
});

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  binFake.reset();
  permissions = ["vault.use", "vault.restore", "vault.manage"];
});

describe("Recovery mode", () => {
  it("shows the banner while the server is in recovery mode, with a link for Vault managers", async () => {
    binFake.on("GET", "/vault/recovery-mode", { active: true });
    permissions = ["vault.use"];
    const { unmount } = wrap(<RecoveryModeBanner />);
    const banner = await screen.findByTestId("vault-recovery-banner");
    expect(within(banner).getByText(/is in recovery mode/)).toBeTruthy();
    expect(within(banner).queryByRole("link")).toBeNull();
    unmount();
    permissions = ["vault.use", "vault.manage"];
    wrap(<RecoveryModeBanner />);
    const link = await screen.findByRole("link", { name: "Review recovery mode" });
    expect(link.getAttribute("href")).toBe("/vault/recovery-mode");
  });

  it("shows no banner outside recovery mode, nor to people without vault.use", async () => {
    binFake.on("GET", "/vault/recovery-mode", { active: false });
    const { unmount } = wrap(<RecoveryModeBanner />);
    await waitFor(() => expect(binFake.sent("GET", "/vault/recovery-mode")).toHaveLength(1));
    expect(screen.queryByTestId("vault-recovery-banner")).toBeNull();
    unmount();
    binFake.reset();
    permissions = ["library.view"];
    wrap(<RecoveryModeBanner />);
    expect(screen.queryByTestId("vault-recovery-banner")).toBeNull();
    expect(binFake.sent("GET", "/vault/recovery-mode")).toHaveLength(0);
  });

  it("shows the checklist and what's held, runs the checks and approves", async () => {
    binFake.on("GET", "/vault/recovery-mode", recoveryMode());
    binFake.on("POST", "/vault/recovery-mode/checks", recoveryMode({ steps: [{ key: "checks", label: "Relationships and permissions validated", status: "done", message: "The restored database passed its checks.", results: { foreign_keys: { status: "passed", message: "Every reference holds." } }, checked_at: AT }] }));
    binFake.on("POST", "/vault/recovery-mode/approve", recoveryMode({ active: false, approved_at: AT, approved_by_id: R_IDS.me }));
    wrap(<RecoveryModePage />);
    const steps = await screen.findByTestId("vault-recovery-steps");
    expect(within(steps).getByText("Database restored")).toBeTruthy();
    expect(within(steps).getByText("Webhook deliveries waiting")).toBeTruthy();
    expect(screen.getByText("Sonara Flow starts no runs.")).toBeTruthy();
    fireEvent.click(screen.getByTestId("vault-recovery-checks"));
    expect(await screen.findByText("References between tables hold")).toBeTruthy();
    fireEvent.click(screen.getByTestId("vault-recovery-approve"));
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(await screen.findByText("Recovery mode is off")).toBeTruthy();
    expect(binFake.sent("POST", "/vault/recovery-mode/approve")[0]?.body).toEqual({ confirm: true });
  });

  it("says when the server is no longer in recovery mode", async () => {
    binFake.on("GET", "/vault/recovery-mode", recoveryMode());
    binFake.on("POST", "/vault/recovery-mode/approve", () => {
      throw conflict("The server isn't in recovery mode.", { reason: "not_in_recovery" });
    });
    wrap(<RecoveryModePage />);
    fireEvent.click(await screen.findByTestId("vault-recovery-approve"));
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(await screen.findByText("The server isn't in recovery mode.")).toBeTruthy();
  });

  it("is for Vault managers only", () => {
    permissions = ["vault.use"];
    wrap(<RecoveryModePage />);
    expect(screen.getByText("Recovery mode isn’t available for your account")).toBeTruthy();
  });
});

describe("Restore tests", () => {
  function answer(items = [restoreTest()]) {
    binFake.on("GET", "/vault/restore-tests", { items, next_cursor: null });
    binFake.on("GET", "/vault/recovery-points", { items: [pointListItem(), pointListItem({ id: R_IDS.point2, categories: ["media"] })], next_cursor: null });
  }

  it("lists tests with each check, the duration and the throughput", async () => {
    answer();
    binFake.on("GET", `/vault/restore-tests/${R_IDS.test}`, restoreTest());
    wrap(<RestoreTests />);
    const row = await screen.findByTestId("vault-restore-test");
    expect(within(row).getByText("Passed")).toBeTruthy();
    fireEvent.click(within(row).getByRole("button", { name: /Details/ }));
    const detail = await within(row).findByTestId("vault-restore-test-detail");
    expect(within(detail).getByText("References between tables hold")).toBeTruthy();
    expect(within(detail).getByText("42 s")).toBeTruthy();
    expect(within(detail).getByText("2.0 MB/s")).toBeTruthy();
    expect(within(detail).getByText("120 tables, 54,000 rows")).toBeTruthy();
  });

  it("explains a test that couldn't run on this server", async () => {
    const test = restoreTest({ status: "not_available", checks: {}, duration_s: null, report: { error: "The database role may not create databases.", reason: "createdb" } });
    answer([test]);
    binFake.on("GET", `/vault/restore-tests/${R_IDS.test}`, test);
    wrap(<RestoreTests />);
    const row = await screen.findByTestId("vault-restore-test");
    expect(within(row).getByText("Couldn’t run here")).toBeTruthy();
    fireEvent.click(within(row).getByRole("button", { name: /Details/ }));
    expect(await within(row).findByText("The database role may not create databases.")).toBeTruthy();
    expect(within(row).getByText(/CREATEDB/)).toBeTruthy();
  });

  it("offers only points that hold the database, and is for Vault managers only", async () => {
    answer([]);
    wrap(<RestoreTests />);
    expect(await screen.findByText("No restore tests yet")).toBeTruthy();
    expect(screen.getByRole("radio", { name: /Database and settings/ }).getAttribute("aria-checked")).toBe("true");
    expect((screen.getByTestId("vault-restore-test-run") as HTMLButtonElement).disabled).toBe(true);
  });

  it("is refused without vault.manage", () => {
    permissions = ["vault.use", "vault.restore"];
    wrap(<RestoreTests />);
    expect(screen.getByText("Restore tests isn’t available for your account")).toBeTruthy();
  });
});

describe("Migration: compare with backups", () => {
  const Part = VaultComparisonView.Component;
  const job = (vault_comparison: JobView["vault_comparison"]) => ({ id: "j", vault_comparison }) as JobView;

  it("links the Explorer's comparison when both points exist", () => {
    const comparison = { state: "ready", from_point_id: R_IDS.point, from_created_at: AT, from_migration_point: true, to_point_id: R_IDS.point2, to_created_at: AT } as const;
    expect(VaultComparisonView.appliesTo?.({ job: job(comparison), canManage: false })).toBe(true);
    expect(VaultComparisonView.appliesTo?.({ job: job(null), canManage: false })).toBe(false);
    expect(VaultComparisonView.permission).toBe("vault.use");
    wrap(<Part job={job(comparison)} canManage={false} />);
    expect(screen.getByText(/made a recovery point for this import/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Compare in the Explorer" }).getAttribute("href")).toBe(`/vault/explorer?from=${R_IDS.point}&to=${R_IDS.point2}`);
  });

  it("says what's missing before a comparison is possible", () => {
    const { unmount } = wrap(<Part job={job({ state: "needs_point", from_point_id: R_IDS.point, from_created_at: AT, from_migration_point: false, to_point_id: null, to_created_at: null })} canManage={false} />);
    expect(screen.getByText(/the newest one before it started/)).toBeTruthy();
    expect(screen.getByText(/Once the next backup makes one/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Compare in the Explorer" })).toBeNull();
    expect(screen.getByRole("link", { name: "Browse the point from before" }).getAttribute("href")).toBe(`/vault/explorer?point=${R_IDS.point}`);
    unmount();
    wrap(<Part job={job({ state: "no_point_before", from_point_id: null, from_created_at: null, from_migration_point: false, to_point_id: null, to_created_at: null })} canManage={false} />);
    expect(screen.getByText(/nothing to compare it with/)).toBeTruthy();
  });
});

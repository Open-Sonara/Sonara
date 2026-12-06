import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ownerLabel, ReportsPage, RollbackPage, SyncPage } from "./composed";
import { fake, IDS, jobView, plan, source } from "./test-fixtures";

let permissions: string[] = ["migration.use"];
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({ useRouter: () => router, useSearchParams: () => new URLSearchParams(), usePathname: () => "/migration", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: IDS.me, permissions }), useAuth: () => ({ user: { id: IDS.me, permissions } }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { fakeClient } = await import("./test-fixtures");
  return { ...actual, ...fakeClient() };
});

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const ADMIN = ["migration.use", "migration.manage"];
const OTHER = "0193a2b4-0000-7000-8000-0000000000e9";
const SECOND = "0193a2b4-0000-7000-8000-0000000000b2";

beforeEach(() => {
  permissions = ["migration.use"];
  fake.reset();
  vi.clearAllMocks();
});

describe("Synchronization page", () => {
  function plans(...items: ReturnType<typeof plan>[]) {
    fake.on("GET", "/migration/plans", { items });
    for (const p of items) fake.on("GET", `/migration/plans/${p.id}/cutover`, { items: [] });
  }

  it("shows a disconnected source as disconnected, with a way to connect it again", async () => {
    plans(plan({ state: "ready" }));
    fake.on("GET", "/migration/sources", { items: [source({ state: "disconnected", disconnected_at: "2026-12-02T10:00:00Z", credential: null })] });
    wrap(<SyncPage />);
    const line = await screen.findByTestId("sync-source");
    expect(line).toHaveTextContent("From Home server");
    expect(within(line).getByText("Disconnected")).toBeInTheDocument();
    expect(within(line).getByRole("link", { name: "Connect it again" })).toHaveAttribute("href", `/migration/sources/${IDS.source}`);
    // never mistaken for a removed source, and nothing offered that would fail
    expect(screen.queryByText(/source was removed/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Synchronize now" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Final sync" })).not.toBeInTheDocument();
    expect(fake.sent("GET", "/migration/sources")[0].query).toMatchObject({ include_disconnected: true });
  });

  it("points to the source when its connection has a problem, and says when a source was removed", async () => {
    plans(plan({ state: "ready" }), plan({ id: IDS.job2, name: "From the old Plex", state: "ready", source_id: SECOND }));
    fake.on("GET", "/migration/sources", { items: [source({ state: "error", last_error: "The server didn’t answer." })] });
    wrap(<SyncPage />);
    const rows = await screen.findAllByTestId("sync-plan");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("Connection problem")).toBeInTheDocument();
    expect(within(rows[0]).getByRole("link", { name: "Check the connection" })).toHaveAttribute("href", `/migration/sources/${IDS.source}`);
    expect(within(rows[1]).queryByTestId("sync-source")).not.toBeInTheDocument();
    expect(within(rows[1]).getAllByText("This plan’s source was removed, so there’s nothing to synchronize from.")).toHaveLength(1);
  });

  it("an active source has no notice", async () => {
    plans(plan({ state: "ready" }));
    fake.on("GET", "/migration/sources", { items: [source()] });
    wrap(<SyncPage />);
    const line = await screen.findByTestId("sync-source");
    expect(line).toHaveTextContent("From Home server");
    expect(within(line).queryByRole("link")).not.toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Synchronize now" })).toBeInTheDocument();
  });

  it("is never a \"not available yet\" notice", async () => {
    plans();
    fake.on("GET", "/migration/sources", { items: [] });
    wrap(<SyncPage />);
    expect(await screen.findByText("No finished configurations")).toBeInTheDocument();
    expect(screen.queryByTestId("not-built")).not.toBeInTheDocument();
  });
});

describe("Reports and Rollback pages", () => {
  function answers() {
    fake.on("GET", "/migration/jobs", {
      items: [
        jobView({ state: "completed", finished_at: "2026-12-01T11:00:00Z" }),
        jobView({ id: IDS.job2, owner_id: OTHER, state: "completed_with_errors", finished_at: "2026-12-02T11:00:00Z" }),
        jobView({ id: "0193a2b4-0000-7000-8000-0000000000c3", state: "running" }),
      ],
      next_cursor: null,
    });
    fake.on("GET", "/migration/plans", { items: [plan({ state: "ready" })] });
    fake.on("GET", "/migration/sources", { items: [source()] });
  }

  it("lets administrators pick everyone's finished migrations, each saying whose it is", async () => {
    permissions = [...ADMIN, "users.manage"];
    answers();
    fake.on("GET", "/users", { items: [{ id: OTHER, username: "sam", display_name: "Sam" }], next_cursor: null });
    wrap(<ReportsPage />);
    const picker = await screen.findByRole("combobox", { name: "Migration" });
    expect(fake.sent("GET", "/migration/jobs")[0].query).toMatchObject({ everyone: true, limit: 100 });
    expect(fake.sent("GET", "/migration/plans")[0].query).toMatchObject({ everyone: true });
    await waitFor(() => expect(fake.sent("GET", "/users")).toHaveLength(1));
    await userEvent.click(picker);
    const options = await screen.findAllByRole("option");
    expect(options).toHaveLength(2); // the running one isn't finished
    expect(options[0]).toHaveTextContent(/^From Navidrome, .+ \(Completed\)$/);
    expect(options[1]).toHaveTextContent(/^From Navidrome, .+, by Sam$/);
  });

  it("names nobody to administrators who can't list accounts", async () => {
    permissions = ADMIN;
    answers();
    wrap(<RollbackPage />);
    await userEvent.click(await screen.findByRole("combobox", { name: "Migration" }));
    expect((await screen.findAllByRole("option"))[1]).toHaveTextContent(/, by someone else$/);
    expect(fake.sent("GET", "/users")).toHaveLength(0);
  });

  it("asks only for one's own migrations otherwise", async () => {
    fake.on("GET", "/migration/jobs", { items: [], next_cursor: null });
    fake.on("GET", "/migration/plans", { items: [] });
    fake.on("GET", "/migration/sources", { items: [] });
    wrap(<ReportsPage />);
    expect(await screen.findByText("No finished migrations")).toBeInTheDocument();
    expect(fake.sent("GET", "/migration/jobs")[0].query).not.toHaveProperty("everyone", true);
    expect(screen.queryByTestId("not-built")).not.toBeInTheDocument();
  });

  it("says whose a migration is only when it isn't one's own", () => {
    const names = new Map([[OTHER, "Sam"]]);
    expect(ownerLabel({ owner_id: IDS.me }, IDS.me, names)).toBeNull();
    expect(ownerLabel({ owner_id: OTHER }, IDS.me, names)).toBe("by Sam");
    expect(ownerLabel({ owner_id: IDS.admin }, IDS.me, names)).toBe("by someone else");
    expect(ownerLabel({ owner_id: null }, IDS.me, names)).toBe("by an account that was removed");
  });
});

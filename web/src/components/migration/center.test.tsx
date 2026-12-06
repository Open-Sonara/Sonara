import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { CredentialSummary, SourceDetail } from "./sources";
import { MigrationHome } from "./migration-home";
import { JobDetail } from "./job-detail";
import { JobsList } from "./jobs";
import { PlanDetail, PlansList } from "./plans";
import { ReviewQueue } from "./reviews";
import { invalidNumbers, MigrationSettingsPage } from "./settings";
import { ReportsPage, RollbackPage, SyncPage } from "./composed";
import { mappingRows, UserMappingsEditor } from "./user-mappings";
import { fake, IDS, jobView, metrics, notBuilt, overview, plan, preview, provider, report, review, settings, source, summary } from "./test-fixtures";

let permissions: string[] = ["migration.use"];
let search = new URLSearchParams();
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), message: vi.fn() }));
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({ useRouter: () => router, useSearchParams: () => search, usePathname: () => "/migration", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: IDS.me, permissions }), useAuth: () => ({ user: { id: IDS.me, permissions } }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { fakeClient } = await import("./test-fixtures");
  return { ...actual, ...fakeClient() };
});

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const ADMIN = ["migration.use", "migration.manage"];

beforeEach(() => {
  permissions = ["migration.use"];
  search = new URLSearchParams();
  fake.reset();
  vi.clearAllMocks();
});

describe("Overview", () => {
  it("invites a newcomer to start, without made-up numbers", async () => {
    fake.on("GET", "/migration/overview", overview());
    wrap(<MigrationHome />);
    expect(await screen.findByText("You haven’t started a migration yet")).toBeInTheDocument();
    expect(screen.queryByText("In progress")).not.toBeInTheDocument();
    expect(screen.queryByRole("switch", { name: "Show everyone’s migrations" })).not.toBeInTheDocument();
  });

  it("shows active jobs with the time left only once measured, approvals, review kinds and results", async () => {
    fake.on(
      "GET",
      "/migration/overview",
      overview({
        counts: { active: 2, awaiting_approval: 1, paused: 0, waiting: 0, completed: 1, completed_with_errors: 0, failed: 0, cancelled: 0, rolled_back: 0 },
        active: [metrics(), metrics({ job_id: IDS.job2, plan: { id: IDS.plan, name: "Measured", mode: "advanced" }, eta_seconds: 150, eta_reason: null, speed: { records_per_s: 2, bytes_per_s: null, samples: 6, span_s: 60 } })],
        awaiting_approval: [summary({ job_id: "a", state: "ready", waiting_for: "approval", plan_name: "Spotify likes" })],
        recent: [summary()],
        reviews: { open: 3, deferred: 1, kinds: { unmatched_recording: 3 } },
        sources: { active: 2, error: 0, disconnected: 0 },
        plans: { draft: 1, ready: 1 },
      }),
    );
    wrap(<MigrationHome />);
    const jobs = await screen.findAllByTestId("active-job");
    expect(jobs).toHaveLength(2);
    expect(within(jobs[0]).getByTestId("job-eta")).toHaveTextContent("Measuring the speed before estimating the time left");
    expect(within(jobs[1]).getByTestId("job-eta")).toHaveTextContent("About 3 minutes left");
    expect(within(jobs[1]).getByText("2.0 records a second")).toBeInTheDocument();
    expect(within(jobs[0]).getByRole("progressbar")).toHaveAccessibleName("From Navidrome: 50% done");
    expect(screen.getByRole("link", { name: /Spotify likes/ })).toHaveAttribute("href", "/migration/jobs/a");
    expect(screen.getByRole("link", { name: /Recording not found/ })).toHaveAttribute("href", "/migration/reviews?kind=unmatched_recording");
    expect(screen.getByRole("link", { name: /Old library/ })).toHaveAttribute("href", `/migration/jobs/${IDS.job2}`);
    expect(screen.getByRole("link", { name: "2 saved configurations" })).toHaveAttribute("href", "/migration/plans");
  });

  it("lets administrators see everyone's migrations", async () => {
    permissions = ADMIN;
    fake.on("GET", "/migration/overview", (_: unknown, query?: Record<string, unknown>) => overview({ everyone: Boolean(query?.everyone) }));
    wrap(<MigrationHome />);
    await userEvent.click(await screen.findByRole("switch", { name: "Show everyone’s migrations" }));
    await screen.findByText("Nobody has started a migration yet");
    expect(fake.sent("GET", "/migration/overview").map((c) => c.query?.everyone)).toEqual([undefined, true]);
  });
});

describe("Jobs", () => {
  it("lists active jobs by their configuration's name", async () => {
    fake.on("GET", "/migration/jobs", { items: [jobView({ counters: { imported: 3 } })], next_cursor: null });
    fake.on("GET", "/migration/plans", { items: [plan()] });
    fake.on("GET", "/migration/sources", { items: [source()] });
    wrap(<JobsList mode="active" />);
    const row = await screen.findByTestId("job-row");
    await waitFor(() => expect(row).toHaveTextContent("From Navidrome"));
    expect(row).toHaveTextContent("3 imported items");
    expect(fake.sent("GET", "/migration/jobs")[0].query).toMatchObject({ active: true, limit: 50 });
  });

  it("shows a ready job's preview and approves exactly that preview", async () => {
    fake.on("GET", `/migration/jobs/${IDS.job}`, jobView({ state: "ready", waiting_for: "approval", approved_at: null, step: "preview" }));
    fake.on("GET", `/migration/jobs/${IDS.job}/metrics`, metrics({ state: "ready" }));
    fake.on("GET", `/migration/jobs/${IDS.job}/preview`, preview());
    fake.on("POST", `/migration/jobs/${IDS.job}/approve`, jobView());
    wrap(<JobDetail id={IDS.job} />);
    expect(await screen.findByTestId("preview-unsupported")).toHaveTextContent("Navidrome keeps no listening history.");
    expect(screen.getByTestId("preview-warnings")).toHaveTextContent("2 tracks weren’t found in your library.");
    await userEvent.click(within(screen.getByTestId("approval-panel")).getByRole("button", { name: /Approve/ }));
    await waitFor(() => expect(fake.sent("POST", `/migration/jobs/${IDS.job}/approve`)).toHaveLength(1));
    expect(fake.sent("POST", `/migration/jobs/${IDS.job}/approve`)[0].body).toMatchObject({ preview_fingerprint: "fp-1" });
  });

  it("follows a running job and pauses it", async () => {
    fake.on("GET", `/migration/jobs/${IDS.job}`, jobView());
    fake.on("GET", `/migration/jobs/${IDS.job}/metrics`, metrics());
    fake.on("POST", `/migration/jobs/${IDS.job}/pause`, jobView({ state: "pausing" }));
    wrap(<JobDetail id={IDS.job} />);
    expect(await screen.findByTestId("job-progress")).toBeInTheDocument();
    expect(screen.getAllByTestId("category-row")).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Pause" }));
    await waitFor(() => expect(fake.sent("POST", `/migration/jobs/${IDS.job}/pause`)).toHaveLength(1));
    expect(toasts.success).toHaveBeenCalledWith("Pausing: it stops after the current batch.");
  });

  it("lists finished migrations with the history's filters", async () => {
    fake.on("GET", "/migration/jobs", { items: [jobView({ state: "completed", finished_at: "2026-12-01T11:00:00Z", open_reviews: 2 })], next_cursor: null });
    fake.on("GET", "/migration/plans", { items: [plan()] });
    fake.on("GET", "/migration/sources", { items: [source()] });
    wrap(<JobsList mode="history" />);
    expect(await screen.findByTestId("migration-history")).toBeInTheDocument();
    expect(await screen.findByTestId("job-row")).toHaveTextContent("2 to review");
    expect(fake.sent("GET", "/migration/jobs")[0].query).not.toHaveProperty("active", true);
    expect(screen.getByRole("combobox", { name: "State" })).toBeInTheDocument();
  });

  it("says when a migration doesn't exist", async () => {
    fake.on("GET", `/migration/jobs/${IDS.job}`, () => {
      throw new ApiError({ status: 404, code: "not_found", message: "Not found" });
    });
    wrap(<JobDetail id={IDS.job} />);
    expect(await screen.findByText("Migration not found")).toBeInTheDocument();
  });
});

describe("Review queue", () => {
  const second = review({ id: IDS.review2, payload: { title: "Second" }, actions: ["confirm", "skip", "defer"] });

  it("decides several items with the actions they share and lists what couldn't be decided", async () => {
    fake.on("GET", "/migration/reviews/counts", { open: 2, deferred: 0, kinds: { unmatched_recording: 2 } });
    fake.on("GET", "/migration/reviews", { items: [review(), second], next_cursor: null });
    fake.on("POST", "/migration/reviews/resolve", { resolved: 1, skipped: [{ id: IDS.review2, reason: "It was decided in the meantime." }] });
    wrap(<ReviewQueue />);
    expect(await screen.findAllByTestId("review-row")).toHaveLength(2);
    await userEvent.click(screen.getByRole("checkbox", { name: "Select all shown items" }));
    const bar = screen.getByRole("region", { name: "Decide the selected items" });
    expect(within(bar).queryByRole("button", { name: "Choose a recording" })).not.toBeInTheDocument();
    expect(within(bar).queryByRole("button", { name: "Confirm" })).not.toBeInTheDocument();
    await userEvent.click(within(bar).getByRole("button", { name: "Skip" }));
    await waitFor(() => expect(fake.sent("POST", "/migration/reviews/resolve")).toHaveLength(1));
    expect(fake.sent("POST", "/migration/reviews/resolve")[0].body).toEqual({ ids: [IDS.review, IDS.review2], action: "skip", data: {} });
    expect(await screen.findByText(/Second: It was decided in the meantime\./)).toBeInTheDocument();
  });

  it("resolves one item, and filters by the migration it came from", async () => {
    search = new URLSearchParams({ job_id: IDS.job });
    fake.on("GET", "/migration/reviews/counts", { open: 1, deferred: 0, kinds: {} });
    fake.on("GET", "/migration/reviews", { items: [review()], next_cursor: null });
    fake.on("POST", `/migration/reviews/${IDS.review}/resolve`, review({ state: "resolved", resolution: "create_wishlist" }));
    wrap(<ReviewQueue />);
    const row = await screen.findByTestId("review-row");
    expect(fake.sent("GET", "/migration/reviews")[0].query).toMatchObject({ job_id: IDS.job });
    expect(screen.getByText("Showing one migration’s items.")).toBeInTheDocument();
    await userEvent.click(within(row).getByRole("button", { name: "Add to wishlist" }));
    await waitFor(() => expect(fake.sent("POST", `/migration/reviews/${IDS.review}/resolve`)[0]?.body).toEqual({ action: "create_wishlist", data: {} }));
  });

  it("says when nothing waits", async () => {
    fake.on("GET", "/migration/reviews/counts", { open: 0, deferred: 0, kinds: {} });
    fake.on("GET", "/migration/reviews", { items: [], next_cursor: null });
    wrap(<ReviewQueue />);
    expect(await screen.findByText("Nothing to review")).toBeInTheDocument();
  });
});

describe("Sources and plans", () => {
  it("describes a stored credential without ever showing it", () => {
    const { container } = render(<CredentialSummary credential={{ ...source().credential!, kind: "api_key", key_hint: "9f2c", remove_after: "never" }} />);
    expect(screen.getByTestId("credential-hint")).toHaveTextContent("API key");
    expect(screen.getByText("ending in 9f2c")).toBeInTheDocument();
    expect(screen.getByText("Kept for later synchronizations until you disconnect the source.")).toBeInTheDocument();
    expect(container.querySelector("input")).toBeNull();
  });

  it("opens drafts in the wizard and finished configurations on their page", async () => {
    fake.on("GET", "/migration/plans", { items: [plan(), plan({ id: "p2", name: "Finished", state: "ready" })] });
    fake.on("GET", "/migration/sources", { items: [source()] });
    wrap(<PlansList />);
    expect(await screen.findByRole("link", { name: /From Navidrome/ })).toHaveAttribute("href", `/migration/new?plan=${IDS.plan}`);
    expect(screen.getByRole("link", { name: /Finished/ })).toHaveAttribute("href", "/migration/plans/p2");
  });
});

describe("Source and configuration pages", () => {
  it("shows a source with what it offers, tests it, and lists the configurations using it", async () => {
    fake.on("GET", `/migration/sources/${IDS.source}`, source());
    fake.on("GET", `/migration/sources/${IDS.source}/capabilities`, report());
    fake.on("GET", "/migration/plans", { items: [plan(), plan({ id: "other", name: "Elsewhere", source_id: "s2" })] });
    fake.on("POST", `/migration/sources/${IDS.source}/test`, { ok: true, detail: null, version: "0.53", installation_id: null, account_ref: "alice" });
    wrap(<SourceDetail id={IDS.source} />);
    expect(await screen.findByRole("heading", { name: "Home server" })).toBeInTheDocument();
    expect(screen.getByTestId("credential-hint")).toHaveTextContent("Password");
    expect(await screen.findByText("Navidrome keeps no listening history.")).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: /From Navidrome/ })).toBeInTheDocument();
    expect(screen.queryByText("Elsewhere")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Test the connection" }));
    await waitFor(() => expect(fake.sent("POST", `/migration/sources/${IDS.source}/test`)).toHaveLength(1));
  });

  it("replaces a server's credential on its page, sent once and never kept, then tests it", async () => {
    permissions = ["migration.use", "migration.manage"];
    const server = source({ adapter: "subsonic", scope: "server", state: "disconnected", credential: null });
    fake.on("GET", `/migration/sources/${IDS.source}`, server);
    fake.on("GET", "/migration/plans", { items: [] });
    fake.on("GET", "/migration/providers", { items: [provider({ id: "subsonic", name: "Subsonic and Navidrome", scopes: ["server"], auth_methods: ["api_key", "password"] }), provider({ id: "files", name: "Playlist files", auth_methods: ["upload"] })] });
    fake.on("PATCH", `/migration/sources/${IDS.source}`, { ...server, state: "active", credential: { ...source().credential!, kind: "api_key", key_hint: "6789" } });
    fake.on("POST", `/migration/sources/${IDS.source}/test`, { ok: true, detail: "Connected.", version: "0.53", installation_id: null, account_ref: null });
    wrap(<SourceDetail id={IDS.source} />);
    const replace = await screen.findByTestId("replace-credential");
    expect(screen.getByText("A new credential reconnects this source.")).toBeInTheDocument();
    const key = within(replace).getByLabelText("API key", { selector: "input[type=password]" });
    await userEvent.type(key, "new-key-0123456789");
    await userEvent.click(within(replace).getByRole("button", { name: "Replace the credential" }));
    await waitFor(() => expect(fake.sent("POST", `/migration/sources/${IDS.source}/test`)).toHaveLength(1));
    expect(fake.sent("PATCH", `/migration/sources/${IDS.source}`)[0].body).toEqual({ credential: { kind: "api_key", secret: "new-key-0123456789" } });
    expect(key).toHaveValue("");
    expect(document.body.innerHTML).not.toContain("new-key-0123456789");
    await waitFor(() => expect(toasts.success).toHaveBeenCalledWith("Credential replaced. The connection works."));
  });

  it("offers no credential to replace for sources read from uploads", async () => {
    fake.on("GET", `/migration/sources/${IDS.source}`, source({ adapter: "files", credential: null }));
    fake.on("GET", "/migration/plans", { items: [] });
    fake.on("GET", `/migration/sources/${IDS.source}/capabilities`, report());
    fake.on("GET", "/migration/providers", { items: [provider({ id: "files", name: "Playlist files", auth_methods: ["upload"] })] });
    wrap(<SourceDetail id={IDS.source} />);
    expect(await screen.findByText("Navidrome keeps no listening history.")).toBeInTheDocument();
    await waitFor(() => expect(fake.sent("GET", "/migration/providers")).toHaveLength(1));
    expect(screen.queryByTestId("replace-credential")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Replace the credential" })).not.toBeInTheDocument();
  });

  it("runs a configuration again, or opens the migration already in progress", async () => {
    fake.on("GET", `/migration/plans/${IDS.plan}`, plan({ state: "ready", wizard_step: "sync" }));
    fake.on("GET", `/migration/sources/${IDS.source}`, source());
    fake.on("GET", "/migration/jobs", { items: [], next_cursor: null });
    fake.on("POST", "/migration/jobs", () => {
      throw new ApiError({ status: 409, code: "conflict", message: "A migration of this source is already in progress.", details: { reason: "job_active", job_id: IDS.job } });
    });
    wrap(<PlanDetail id={IDS.plan} />);
    expect(await screen.findByRole("heading", { name: "What it imports" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Accounts" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Run it again" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith(`/migration/jobs/${IDS.job}`));
  });
});

describe("Settings", () => {
  it("is for administrators only", () => {
    wrap(<MigrationSettingsPage />);
    expect(screen.getByText("Only administrators change the Migration center’s settings")).toBeInTheDocument();
    expect(fake.calls).toEqual([]);
  });

  it("checks the limits and saves the whole group", async () => {
    permissions = ADMIN;
    fake.on("GET", "/settings/migration", settings());
    fake.on("PUT", "/settings/migration", (body: unknown) => body);
    wrap(<MigrationSettingsPage />);
    const batch = await screen.findByRole("textbox", { name: "Batch size" });
    await userEvent.clear(batch);
    await userEvent.type(batch, "5");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.getByText("Between 50 and 1,000")).toBeInTheDocument();
    await userEvent.type(batch, "00");
    await userEvent.click(screen.getByRole("switch", { name: /This machine/ }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(fake.sent("PUT", "/settings/migration")).toHaveLength(1));
    expect(fake.sent("PUT", "/settings/migration")[0].body).toMatchObject({ batch_size: 500, allow_loopback: true, max_upload_mb: 2048 });
  });

  it("names the limits that are out of range", () => {
    expect(invalidNumbers(settings())).toEqual([]);
    expect(invalidNumbers(settings({ batch_size: 10, max_concurrent_jobs: 1.5, history_dedupe_seconds: 0 }))).toEqual(["max_concurrent_jobs", "batch_size"]);
  });
});

describe("Pages made of other builders' parts", () => {
  it("are shown once their parts work, never as a \"not available yet\" notice", () => {
    fake.on("GET", "/migration/plans", { items: [] });
    fake.on("GET", "/migration/sources", { items: [] });
    fake.on("GET", "/migration/jobs", { items: [] });
    for (const Page of [SyncPage, ReportsPage, RollbackPage]) {
      const { unmount } = wrap(<Page />);
      expect(screen.queryByTestId("not-built")).not.toBeInTheDocument();
      unmount();
    }
  });
});

describe("User mapping", () => {
  const mapped = plan({ source_id: IDS.source, user_mappings: [{ source_user_id: "u2", source_user_name: "bob", action: "create", user_id: IDS.user, invite_id: "inv", confirmed_at: null }] });

  it("joins discovered accounts, mappings and account states", () => {
    const rows = mappingRows(
      [{ source_user_id: "u1", name: "alice", display_name: "Alice", is_admin: true, readable: {}, mapping: null, suggestions: [] }],
      [{ source_user_id: "u2", source_user_name: "bob", action: "exclude", user_id: null, invite_id: null, confirmed_at: null }],
      [],
    );
    expect(rows.map((r) => [r.source_user_id, r.mapping?.action ?? null])).toEqual([
      ["u1", null],
      ["u2", "exclude"],
    ]);
  });

  it("lists conflicts, says when the source's accounts can't be read, and shows a claim link once", async () => {
    permissions = ADMIN;
    fake.on("GET", `/migration/plans/${IDS.plan}/user-mappings`, {
      items: mapped.user_mappings,
      conflicts: [{ kind: "missing_account", severity: "blocking", text: "carol’s data goes to an account that no longer exists.", source_user_ids: ["u3"], user_id: null }],
    });
    fake.on("GET", `/migration/plans/${IDS.plan}/accounts`, {
      items: [{ source_user_id: "u2", action: "create", user_id: IDS.user, username: "bob", display_name: "Bob", active: false, claimed: false, invite: { id: "inv", status: "pending", expires_at: "2026-12-15T10:00:00Z" } }],
      conflicts: [],
    });
    fake.on("GET", `/migration/plans/${IDS.plan}/user-suggestions`, () => {
      throw notBuilt("Discovering source accounts");
    });
    fake.on("GET", "/users", { items: [], next_cursor: null });
    fake.on("POST", `/migration/plans/${IDS.plan}/user-mappings/u2/claim-link`, { invite_id: "inv2", user_id: IDS.user, username: "bob", token: "secret-token", path: "/register?invite=secret-token", expires_at: "2026-12-20T10:00:00Z" });
    wrap(<UserMappingsEditor plan={mapped} />);
    expect(await screen.findByRole("list", { name: "Conflicts" })).toHaveTextContent("carol’s data goes to an account that no longer exists.");
    expect(await screen.findByText("This source doesn’t list its accounts")).toBeInTheDocument();
    expect(screen.queryByText(/isn’t available on this server/)).not.toBeInTheDocument();
    const row = screen.getByTestId("user-mapping-row");
    expect(row).toHaveTextContent(/Account bob waits to be claimed/);
    await userEvent.click(within(row).getByRole("button", { name: /Claim link/ }));
    await userEvent.click(screen.getByRole("button", { name: /Create the link/ }));
    const link = await screen.findByTestId("claim-link");
    expect(within(link).getByRole("textbox", { name: "Claim link" })).toHaveValue(`${window.location.origin}/register?invite=secret-token`);
    expect(within(link).getByText(/it isn’t shown again/)).toBeInTheDocument();
    expect(fake.sent("POST", `/migration/plans/${IDS.plan}/user-mappings/u2/claim-link`)[0].body).toEqual({ email: null, expires_in_hours: 336 });
  });
});

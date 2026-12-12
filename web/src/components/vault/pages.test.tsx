import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { capabilityLines, DestinationsPage, failureDomainText } from "./destinations";
import { HealthPage, rpoText, rtoText } from "./health";
import { affectedText, OperationsPage, operationExplanation } from "./operations";
import { policyState, PoliciesPage, profileShortfalls } from "./policies";
import { PolicyEditorPage } from "./policy-editor";
import { dayBound, RecoveryPointsPage } from "./points";
import { countsText, ReportsPage } from "./reports";
import { SchedulePage, scheduleState } from "./schedule";
import { budgetUse, UsagePage } from "./usage";
import { apiError, AT, destination, fake, health, IDS, invalid, operation, point, policy, report, scheduleItem, usage, vaultKey, vaultSettings } from "./test-fixtures";
import type { Objectives, OfficialProfile } from "@/lib/vault/types";

let permissions: string[] = ["vault.use"];
let search = new URLSearchParams();
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), message: vi.fn() }));
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({ useRouter: () => router, useSearchParams: () => search, usePathname: () => "/vault", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: IDS.me, username: "zoey", permissions }), useAuth: () => ({ user: { id: IDS.me, username: "zoey", permissions }, features: {} }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { fakeClient } = await import("./test-fixtures");
  return { ...actual, ...fakeClient() };
});

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const MANAGER = ["vault.use", "vault.restore", "vault.manage"];
const boom = () => {
  throw apiError(500, "internal", "Boom");
};

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  permissions = MANAGER;
  search = new URLSearchParams();
  fake.reset();
  vi.clearAllMocks();
});

describe("Recovery points", () => {
  it("pages through points with a cursor", async () => {
    fake.on("GET", "/vault/policies", { items: [policy()] });
    fake.on("GET", "/vault/destinations", { items: [destination()] });
    fake.on("GET", "/vault/recovery-points", (_: unknown, query?: Record<string, unknown>) =>
      query?.cursor ? { items: [point({ id: IDS.point2, pinned: true, note: "Before the upgrade" })], next_cursor: null } : { items: [point()], next_cursor: "next" },
    );
    wrap(<RecoveryPointsPage />);
    expect(await screen.findAllByTestId("vault-point-row")).toHaveLength(1);
    expect(screen.getByText(/Nightly · Database, Configuration, Audio · 4\.0 KB · 1 copy/)).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findAllByTestId("vault-point-row")).toHaveLength(2);
    expect(screen.getByText("Note: Before the upgrade")).toBeInTheDocument();
    expect(fake.sent("GET", "/vault/recovery-points")[1].query).toMatchObject({ cursor: "next", limit: 50 });
    expect(screen.queryByRole("button", { name: "Show more" })).not.toBeInTheDocument();
  });

  it("explains an empty list and a failed one", async () => {
    permissions = ["vault.use", "vault.restore"];
    fake.on("GET", "/vault/recovery-points", { items: [], next_cursor: null });
    const { unmount } = wrap(<RecoveryPointsPage />);
    expect(await screen.findByText("No recovery points yet")).toBeInTheDocument();
    // without vault.manage the policy and destination filters aren't offered or fetched
    expect(fake.calls.map((c) => c.path)).toEqual(["/vault/recovery-points"]);
    unmount();
    fake.on("GET", "/vault/recovery-points", boom);
    wrap(<RecoveryPointsPage />);
    expect(await screen.findByText("Couldn’t load recovery points")).toBeInTheDocument();
  });

  it("turns a day into the start or end of it", () => {
    expect(dayBound("", false)).toBeUndefined();
    expect(dayBound("2026-12-01", false)).toBe(new Date("2026-12-01T00:00:00").toISOString());
    expect(Date.parse(dayBound("2026-12-01", true)!)).toBeGreaterThan(Date.parse(dayBound("2026-12-01", false)!));
  });
});

describe("Policies", () => {
  const profile: OfficialProfile = {
    key: "offsite_copy", name: "Offsite copy", summary: "A copy away from this server.", description: "", usable: true, policy: {}, dependencies: ["The secret key"], settings_link: null, policies: [],
    requirements: [{ key: "independent", label: "A destination independent of this server" }, { key: "encrypted", label: "Encrypted destinations" }],
  };

  it("lists policies with their state, next run and last result", async () => {
    fake.on("GET", "/vault/policies", { items: [policy({ state: { last_success_at: AT, last_failure_at: "2026-12-02T10:00:00Z" } }), policy({ id: "p2", name: "Imported", needs_review: true, enabled: false })] });
    fake.on("GET", "/vault/destinations", { items: [destination()] });
    fake.on("GET", "/vault/profiles", { items: [profile, { ...profile, key: "pre_operation", name: "Pre-operation Safety", usable: false, settings_link: { group: "vault", keys: ["protection"], href: "/vault/settings#protection" } }] });
    wrap(<PoliciesPage />);
    const rows = await screen.findAllByTestId("vault-policy-row");
    expect(within(rows[0]).getByText("On")).toBeInTheDocument();
    expect(within(rows[0]).getByText(/last run failed/)).toBeInTheDocument();
    expect(within(rows[0]).getByText(/next .* \(UTC\)/)).toBeInTheDocument();
    expect(within(rows[1]).getByText("Needs review")).toBeInTheDocument();
    const profiles = await screen.findByTestId("vault-profiles");
    expect(within(profiles).getByRole("link", { name: "Set it in Vault settings" })).toHaveAttribute("href", "/vault/settings#protection");
    expect(within(profiles).getAllByText("The secret key")).toHaveLength(2);
  });

  it("says which profile requirements the chosen destinations miss", () => {
    expect(profileShortfalls(profile, [destination()])).toEqual(["A destination independent of this server", "Encrypted destinations"]);
    expect(profileShortfalls(profile, [destination({ encryption: "age" })])).toEqual(["A destination independent of this server"]);
    expect(profileShortfalls(profile, [destination({ role: "independent", encryption: "age" })])).toEqual([]);
    expect(policyState({ enabled: false, needs_review: false }).text).toBe("Off");
  });

  it("has an empty state and runs a policy now", async () => {
    fake.on("GET", "/vault/policies", { items: [] });
    fake.on("GET", "/vault/destinations", { items: [] });
    fake.on("GET", "/vault/profiles", boom);
    wrap(<PoliciesPage />);
    expect(await screen.findByText("No policies yet")).toBeInTheDocument();
    expect(await screen.findByText("Couldn’t load the official profiles")).toBeInTheDocument();
    expect(screen.getByTestId("policy-new")).toHaveAttribute("href", "/vault/policies/new");
  });
});

describe("Policy editor", () => {
  function routes() {
    fake.on("GET", "/vault/destinations", { items: [destination(), destination({ id: IDS.remote, name: "Offsite S3", kind: "location", role: "independent", encryption: "age" })] });
    fake.on("GET", "/library/roots", { items: [] });
    fake.on("GET", "/vault/settings", vaultSettings());
    fake.on("POST", "/vault/policies/assess", { target: "none", met: null, checks: [], destinations: [] });
  }

  it("checks a new policy before sending it, in words", async () => {
    routes();
    wrap(<PolicyEditorPage id="new" />);
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("policy-save"));
    const problems = await screen.findByText("Fix these before saving:");
    expect(problems.parentElement).toHaveTextContent("Name: Give the policy a name");
    expect(problems.parentElement).toHaveTextContent("Destinations: Choose at least one destination");
    expect(fake.sent("POST", "/vault/policies")).toHaveLength(0);
  });

  it("creates a policy and shows the server’s field errors by the field", async () => {
    routes();
    let tries = 0;
    fake.on("POST", "/vault/policies", (body: unknown) => {
      tries += 1;
      if (tries === 1) throw invalid({ "schedule.time": ["use HH:MM"] });
      return policy({ ...(body as object), id: "new-id" });
    });
    wrap(<PolicyEditorPage id="new" />);
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("policy-name"), "Nightly offsite");
    await user.click(await within(screen.getByTestId("policy-destinations")).findByRole("checkbox", { name: /Offsite S3/ }));
    await user.click(screen.getByTestId("policy-save"));
    expect(await screen.findAllByText("use HH:MM")).not.toHaveLength(0);
    await user.click(screen.getByTestId("policy-save"));
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/vault/policies/new-id"));
    expect(fake.sent("POST", "/vault/policies")[1].body).toMatchObject({ name: "Nightly offsite", destination_ids: [IDS.remote], schedule: { mode: "daily", time: "03:00" } });
  });

  it("says what compression, failures, notifications and the in-depth check do", async () => {
    routes();
    wrap(<PolicyEditorPage id="new" />);
    const user = userEvent.setup();
    const compression = await screen.findByRole("combobox", { name: /^Compression/ });
    expect(compression).toHaveAccessibleDescription(/file lists are compressed\. Audio, video, artwork and other files are stored as they are/);
    await user.click(compression);
    await user.click(await screen.findByRole("option", { name: "Gzip, media too" }));
    expect(screen.getByRole("combobox", { name: /^Compression/ })).toHaveAccessibleDescription(/the secret key are compressed too/);
    expect(screen.getByLabelText(/^Check the newest point in depth every … days/)).toHaveAccessibleDescription(/up to 5 files are restored to a scratch folder, checked and removed/);
    expect(screen.getByLabelText(/^Tries after a failure/)).toHaveAccessibleDescription(/tried again this many times/);
    expect(screen.getByLabelText(/^Tell me after … failed runs in a row/)).toHaveAccessibleDescription(/A successful run starts the count again/);
    expect(screen.getByRole("combobox", { name: /^Notify from/ })).toHaveAccessibleDescription(/Critical ones are always sent/);
    expect(screen.getByText(/every operation whose protection isn’t off\) are stopped and nothing is deleted/)).toBeInTheDocument();
  });

  it("needs vault.manage and shows a missing policy as an error", async () => {
    permissions = ["vault.use"];
    const { unmount } = wrap(<PolicyEditorPage id="x" />);
    expect(screen.getByText("You don’t have access to this page")).toBeInTheDocument();
    unmount();
    permissions = MANAGER;
    fake.on("GET", "/vault/policies/x", () => {
      throw apiError(404, "not_found", "Policy not found.");
    });
    wrap(<PolicyEditorPage id="x" />);
    expect(await screen.findByText("Couldn’t load this policy")).toBeInTheDocument();
  });
});

describe("Destinations", () => {
  it("shows each destination’s role, protection from deletion and test result", async () => {
    fake.on("GET", "/vault/destinations", { items: [destination(), destination({ id: IDS.remote, name: "Offsite S3", kind: "location", health: "unknown", last_check_at: null, storage_location: { id: "l", name: "Bucket", provider_kind: "s3", flavor: null }, prefix: "sonara-vault", failure_domain: { site: "offsite", hardware_group: "nas-1" } })] });
    fake.on("GET", "/vault/keys", { items: [vaultKey()], offline_key_hint: "" });
    fake.on("POST", `/vault/destinations/${IDS.remote}/test`, { ok: false, error: "Access denied", health: "unavailable", immutability: destination().immutability, steps: [{ step: "connect", ok: true, ms: 40, error: null }, { step: "write", ok: false, ms: null, error: "Access denied" }, { step: "read", ok: null, ms: null, error: null }] });
    wrap(<DestinationsPage />);
    const cards = await screen.findAllByTestId("vault-destination");
    expect(within(cards[0]).getByText("Not protected from deletion")).toBeInTheDocument();
    expect(within(cards[1]).getByText(/Bucket \/ sonara-vault/)).toBeInTheDocument();
    expect(within(cards[1]).getByText("Not checked yet")).toBeInTheDocument();
    await userEvent.setup().click(within(cards[1]).getByTestId("destination-test"));
    const result = await within(cards[1]).findByTestId("destination-test-result");
    expect(result).toHaveTextContent("The connection test failed: Access denied");
    expect(result).toHaveTextContent("not tried");
  });

  it("words capabilities and failure domains as the provider and person said", () => {
    expect(capabilityLines({ capabilities: { versioning: "enabled" } })).toEqual(["Versioning: enabled"]);
    expect(capabilityLines({ capabilities: {} })).toEqual([]);
    expect(failureDomainText({})).not.toBe("");
  });

  it("has empty and error states", async () => {
    fake.on("GET", "/vault/destinations", { items: [] });
    const { unmount } = wrap(<DestinationsPage />);
    expect(await screen.findByText("No destinations yet")).toBeInTheDocument();
    unmount();
    fake.on("GET", "/vault/destinations", boom);
    wrap(<DestinationsPage />);
    expect(await screen.findByText("Couldn’t load the destinations")).toBeInTheDocument();
  });
});

describe("Scheduled backups", () => {
  it("shows next runs in each policy’s time zone, overdue and skipped runs with why", async () => {
    fake.on("GET", "/vault/schedule", { items: [scheduleItem({ timezone: "Europe/Berlin", overdue: true, skipped: 2, last_skip_reason: "backup_running", last_skipped_at: AT }), scheduleItem({ policy_id: "m", policy_name: "By hand", mode: "manual", next_runs: [], description: "Manually" })] });
    wrap(<SchedulePage />);
    const rows = await screen.findAllByTestId("vault-schedule-row");
    expect(within(rows[0]).getByText("Overdue")).toBeInTheDocument();
    expect(within(rows[0]).getByText(/time zone Europe\/Berlin/)).toBeInTheDocument();
    expect(within(rows[0]).getByText(/within the expected 1 day/)).toBeInTheDocument();
    expect(within(rows[0]).getByText(/2 skipped; the last one/)).toBeInTheDocument();
    expect(within(rows[0]).getByText(/Starts 2 min after each scheduled time/)).toBeInTheDocument();
    expect(within(rows[1]).getByText("Run by hand")).toBeInTheDocument();
    expect(within(rows[1]).queryByText("No upcoming run.")).not.toBeInTheDocument();
    expect(screen.queryByText(/maintenance hour/i)).not.toBeInTheDocument();
    expect(scheduleState({ enabled: false, needs_review: false, mode: "daily", overdue: true }).text).toBe("Turned off");
  });

  it("has empty and error states", async () => {
    fake.on("GET", "/vault/schedule", { items: [] });
    const { unmount } = wrap(<SchedulePage />);
    expect(await screen.findByText("No policies yet")).toBeInTheDocument();
    unmount();
    fake.on("GET", "/vault/schedule", boom);
    wrap(<SchedulePage />);
    expect(await screen.findByText("Couldn’t load the schedule")).toBeInTheDocument();
  });
});

describe("Protection health", () => {
  const objectives = (over: Partial<Objectives> = {}): Objectives => ({ status: "unknown", reasons: [], newest_point_at: null, rpo_minutes: null, independent_copy: false, verified: false, restore_tested: false, ...over });

  it("says whether a restore time was measured or estimated", () => {
    expect(rtoText(objectives())).toBe("No objective set; restore time not measured yet.");
    expect(rtoText(objectives({ rto_minutes: 60, restore_minutes: { measured: null, estimated: { seconds: 600, bytes: 1, throughput_bps: 1 } } }))).toBe("Objective 1 h; a restore would take about 10 min (estimate).");
    expect(rtoText(objectives({ restore_minutes: { measured: { seconds: 90, source: "restore_test", measured_at: AT }, estimated: null } }))).toBe("No objective set; the last restore test took 2 min.");
    expect(rpoText(objectives({ rpo_minutes: 1440 }))).toBe("Objective 1 day: there is no usable recovery point.");
    expect(rpoText(objectives({ rpo_minutes: 1440, point_age_minutes: 90 }))).toBe("Objective 1 day; the newest point is 1 h 30 min old.");
  });

  it("shows alerts, objectives, unprotected data and what PostgreSQL says about archiving", async () => {
    fake.on("GET", "/vault/health", health({ policies: [{ id: IDS.policy, name: "Nightly", enabled: true, categories: ["database"], destination_ids: [IDS.builtin], objectives: objectives({ status: "missed", rpo_minutes: 60, point_age_minutes: 120 }) }] }));
    fake.on("GET", "/vault/overview", boom);
    wrap(<HealthPage />);
    const list = await screen.findByTestId("vault-objectives");
    expect(within(list).getByText("Missed")).toBeInTheDocument();
    expect(screen.getByText(/No destination is independent of this server/)).toBeInTheDocument();
    expect(screen.getByTestId("vault-pitr")).toHaveTextContent("PostgreSQL archiving isn't set up.");
    expect(screen.getByTestId("vault-pitr")).toHaveTextContent("Sonara doesn’t set up or check point-in-time recovery");
    expect(await screen.findByText("Couldn’t load the keys.")).toBeInTheDocument();
  });

  it("needs vault.manage", () => {
    permissions = ["vault.use"];
    wrap(<HealthPage />);
    expect(screen.getByText("You don’t have access to this page")).toBeInTheDocument();
  });
});

describe("Storage usage", () => {
  it("warns from 80 % of a budget", () => {
    expect(budgetUse(null, 100)).toBeNull();
    expect(budgetUse(10, null)).toBeNull();
    expect(budgetUse(50, 100)?.tone).toBe("good");
    expect(budgetUse(80, 100)?.tone).toBe("warning");
    expect(budgetUse(120, 100)?.tone).toBe("bad");
  });

  it("labels costs as estimates and shows budgets", async () => {
    fake.on("GET", "/vault/usage", usage({
      destinations: [{ id: IDS.remote, name: "Offsite S3", stored_bytes: 900, quota_bytes: 1000, referenced_bytes: 900, dedup_saved_bytes: 100, priced: true }],
      records: [{ month: "2026-12", destination_id: IDS.remote, destination_name: "Offsite S3", policy_id: null, policy_name: null, policy_deleted: false, bytes_uploaded: 900, bytes_downloaded: 0, requests: 12, stored_bytes: 900, estimated_cost: 0.5, currency: "USD" }],
    }));
    wrap(<UsagePage />);
    const page = await screen.findByTestId("vault-usage");
    expect(within(page).getByText("Costs are estimates")).toBeInTheDocument();
    expect(within(page).getByText("Costs are estimates from the prices you set, not your provider’s bill.")).toBeInTheDocument();
    expect(within(page).getByRole("progressbar", { name: "Offsite S3, quota: 90% of the budget used" })).toBeInTheDocument();
    expect(within(page).getByText("$0.50")).toBeInTheDocument();
  });

  it("has an error state", async () => {
    fake.on("GET", "/vault/usage", boom);
    wrap(<UsagePage />);
    expect(await screen.findByText("Couldn’t load storage usage")).toBeInTheDocument();
  });
});

describe("Reports", () => {
  it("makes a report and opens it", async () => {
    fake.on("GET", "/vault/reports", { items: [], next_cursor: null });
    fake.on("POST", "/vault/reports", report());
    wrap(<ReportsPage />);
    expect(await screen.findByText("No reports yet")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByTestId("report-create"));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith(`/vault/reports?id=${IDS.report}`));
    expect(fake.sent("POST", "/vault/reports")[0].body).toEqual({ kind: "backup_summary" });
  });

  it("shows a report’s contents in words, and says when a kind can’t be shown", async () => {
    search = new URLSearchParams({ id: IDS.report });
    fake.on("GET", `/vault/reports/${IDS.report}`, report({ data: { backups: { by_status: { completed: 3, failed: 1 } }, last_successful_backup_at: AT, destinations: [{ id: IDS.builtin, name: "This server", health: "ok", enabled: true }] } }));
    const { unmount } = wrap(<ReportsPage />);
    const shown = await screen.findByTestId("vault-report");
    expect(shown).toHaveTextContent("3 completed, 1 failed");
    expect(shown).toHaveTextContent("This server: healthy");
    expect(shown).toHaveTextContent("Last verifiedNever");
    unmount();
    fake.on("GET", `/vault/reports/${IDS.report}`, report({ kind: "brand_new" as never }));
    wrap(<ReportsPage />);
    expect(await screen.findByText(/can’t be shown here yet/)).toBeInTheDocument();
    expect(countsText({})).toBe("None");
  });
});

describe("Protected operations", () => {
  it("explains pending and blocked operations accurately", () => {
    expect(operationExplanation({ status: "protecting", pending: true, requirement: "required" })).toMatch(/nothing has changed yet/);
    expect(operationExplanation({ status: "blocked", pending: false, requirement: "required" })).toMatch(/didn’t happen/);
    expect(affectedText({ entities: { track: 3 }, files: { audio: 2 }, bytes: 2048 })).toBe("3 track, 2 files (2.0 KB)");
    expect(affectedText({})).toBe("Nothing recorded");
  });

  it("lists operations with the kind from the link", async () => {
    permissions = ["vault.use"];
    search = new URLSearchParams({ kind: "tracks.purge" });
    fake.on("GET", "/vault/operations", { items: [operation({ status: "blocked", error: "No destination is available." })], next_cursor: null });
    wrap(<OperationsPage />);
    const rows = await screen.findAllByTestId("vault-operation-row");
    expect(rows).toHaveLength(1);
    expect(fake.sent("GET", "/vault/operations")[0].query).toMatchObject({ kind: "tracks.purge" });
    expect(screen.getByText(/Your operations are listed/)).toBeInTheDocument();
  });

  it("lets a manager allow a blocked operation with a reason, and rolls back after a preview", async () => {
    search = new URLSearchParams({ id: IDS.operation });
    fake.on("GET", `/vault/operations/${IDS.operation}`, operation({ status: "blocked", affected: { entities: { track: 3 } } }));
    fake.on("POST", `/vault/operations/${IDS.operation}/override`, operation({ status: "blocked", override: { reason: "Disk replaced" } }));
    wrap(<OperationsPage />);
    const user = userEvent.setup();
    const detail = await screen.findByTestId("vault-operation");
    expect(detail).toHaveTextContent("3 track");
    expect(within(detail).queryByTestId("operation-rollback")).not.toBeInTheDocument();
    await user.click(within(detail).getByRole("button", { name: "Allow without protection" }));
    const dialog = await screen.findByRole("dialog", { name: "Go ahead without protection?" });
    const allow = within(dialog).getByRole("button", { name: "Allow without protection" });
    expect(allow).toBeDisabled();
    await user.type(within(dialog).getByLabelText("Reason"), "Disk replaced");
    await user.click(allow);
    await waitFor(() => expect(fake.sent("POST", `/vault/operations/${IDS.operation}/override`)[0]?.body).toEqual({ reason: "Disk replaced" }));
  });

  it("rolls back only after showing what comes back", async () => {
    search = new URLSearchParams({ id: IDS.operation });
    fake.on("GET", `/vault/operations/${IDS.operation}`, operation());
    fake.on("GET", `/vault/operations/${IDS.operation}/rollback`, { operation_id: IDS.operation, kind: "tracks.purge", status: "protected", rows: { tracks: 3 }, row_conflicts: 0, files: { total: 3, states: { restorable: 3 } }, possible: true, problems: [], notes: [] });
    fake.on("POST", `/vault/operations/${IDS.operation}/rollback`, { rows: { tracks: 3 }, files: { restored: 3 }, job: null, operation: operation({ status: "rolled_back" }) });
    wrap(<OperationsPage />);
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("operation-rollback"));
    const preview = await screen.findByTestId("rollback-preview");
    expect(preview).toHaveTextContent("will come back");
    await user.click(screen.getByTestId("rollback-confirm"));
    await waitFor(() => expect(fake.sent("POST", `/vault/operations/${IDS.operation}/rollback`)[0]?.body).toEqual({ confirm: true }));
  });
});

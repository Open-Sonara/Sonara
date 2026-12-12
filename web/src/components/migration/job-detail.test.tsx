import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { JobView } from "@/lib/migration/types";
import { JobDetail } from "./job-detail";
import { JOB_PARTS } from "./parts";
import { PartPanel } from "./shared";
import { fake, IDS, jobView, metrics, preview } from "./test-fixtures";

let permissions: string[] = ["migration.use"];

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/migration", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() } }));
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

const AT = "2026-12-01T10:00:00Z";
const finished = (over: Partial<JobView> = {}) => jobView({ state: "completed", step: null, finished_at: AT, ...over });

function followup(over: Record<string, unknown> = {}) {
  return {
    job_id: IDS.job, state: "completed", policy: "defer", finished: true, reviewed_at: null, can_review: true,
    events: { stored: 5, pending: 5, replayed: 0, not_kept: 0, deferred: { "track.liked": 5 }, suppressed: {} },
    event_types: [{ event_type: "track.liked", label: "Liked tracks", pending: 5, people: 1 }], workflows: [], monitoring: {}, replay_limit: 500, max_deferred: 10000,
    ...over,
  }; // prettier-ignore
}

function monitoring(items: Record<string, number> = {}) {
  return {
    job_id: IDS.job, can_activate: true, monitoring_enabled: true, unavailable_reason: null,
    items: { artists: 0, releases: 0, collections: 0, targets: 0, subscriptions: 0, profiles: 0, ...items },
    requests: { first_checks: 3, per_week: 3, per_day: 1, daily_budget: 5000, used_today: 0, estimate: true },
    stagger: { window_hours: 84, per_call: 200, refresh_interval_hours: 168 }, limits: [],
    acquisition: { automatic: false, acquiring: 0, note: "Automatic acquisition stays off for imported monitoring." }, profiles: [], monitored_artists: 0,
  }; // prettier-ignore
}

const REPORT = { job: jobView(), report: { state: "completed", kind: "import", outcome: "completed", summary: ["12 playlists imported."], categories: [], totals: {} }, journal: {} };

function answer(job: JobView, { follow = followup(), watch = monitoring() }: { follow?: unknown; watch?: unknown } = {}) {
  fake.on("GET", `/migration/jobs/${job.id}`, job);
  fake.on("GET", `/migration/jobs/${job.id}/metrics`, metrics({ state: job.state, finished_at: job.finished_at }));
  fake.on("GET", `/migration/jobs/${job.id}/report`, REPORT);
  fake.on("GET", `/migration/jobs/${job.id}/followup`, follow);
  fake.on("GET", `/migration/jobs/${job.id}/monitoring`, watch);
  fake.on("GET", `/migration/jobs/${job.id}/preview`, preview());
}

const headings = (job: JobView) => JOB_PARTS.filter((p) => !p.appliesTo || p.appliesTo({ job, canManage: false })).map((p) => p.heading);

beforeEach(() => {
  permissions = ["migration.use"];
  fake.reset();
  vi.clearAllMocks();
});

describe("the job page's parts", () => {
  it("come in a fixed order, each only where it applies", () => {
    expect(JOB_PARTS.map((p) => p.heading)).toEqual(["Report", "Audio files", "Follow-up automation", "Imported monitoring", "Smart playlist rules", "Compare with backups", "Roll back"]);
    // a preview waiting for approval: only the smart playlist rules, which can still be changed
    expect(headings(jobView({ state: "ready", step: "preview", approved_at: null }))).toEqual(["Smart playlist rules"]);
    // still making the preview: nothing yet
    expect(headings(jobView({ state: "running", step: "discover", approved_at: null, preview_at: null }))).toEqual([]);
    // running after approval
    expect(headings(jobView())).toEqual(["Report", "Follow-up automation", "Roll back"]);
    // finished, with audio files and smart playlists
    const stages = [
      { category: "media", stage: "media", position: 10, state: "completed", counters: {}, failures: 0, error: null, started_at: AT, finished_at: AT },
      { category: "smart_playlists", stage: "apply", position: 80, state: "completed", counters: {}, failures: 0, error: null, started_at: AT, finished_at: AT },
    ] as JobView["stages"];
    expect(headings(finished({ stages }))).toEqual(["Report", "Audio files", "Follow-up automation", "Imported monitoring", "Smart playlist rules", "Roll back"]);
    // Sonara Vault's comparison, when the server sends one (people with vault.use, runs that import)
    const comparison = { state: "ready", from_point_id: IDS.me, from_created_at: AT, from_migration_point: true, to_point_id: IDS.me, to_created_at: AT } as const;
    expect(headings(finished({ stages, vault_comparison: comparison }))).toEqual(["Report", "Audio files", "Follow-up automation", "Imported monitoring", "Smart playlist rules", "Compare with backups", "Roll back"]);
    // a preview that failed before approval keeps its report, and nothing it never did can be rolled back
    expect(headings(jobView({ state: "failed", approved_at: null }))).toEqual(["Report"]);
    // exports and rollbacks are jobs too, with a report only
    expect(headings(finished({ kind: "export_bundle", preview_at: null }))).toEqual(["Report"]);
    expect(headings(finished({ kind: "rollback", preview_at: null }))).toEqual(["Report"]);
  });

  it("hide their panel when they have nothing to show", () => {
    const { container } = render(<PartPanel heading="Imported monitoring">{null}</PartPanel>);
    const panel = container.querySelector("section");
    expect(panel?.className).toContain("has-[>[data-part-body]:empty]:hidden");
    expect(panel?.querySelector("[data-part-body]")).toBeEmptyDOMElement();
    expect(within(panel as HTMLElement).getByRole("heading", { name: "Imported monitoring" })).toHaveAttribute("id", "part-imported-monitoring");
  });
});

describe("what to do next", () => {
  it("lists the reviews, the follow-up and the paused monitoring of a finished migration, with links to each", async () => {
    const job = finished({ open_reviews: 2, counters: { deferred: { "track.liked": 5 } } });
    answer(job, { watch: monitoring({ artists: 3, subscriptions: 1 }) });
    wrap(<JobDetail id={job.id} />);
    const next = await screen.findByRole("region", { name: "What to do next" });
    expect(await within(next).findByTestId("next-monitoring")).toHaveTextContent("Imported monitoring waits, paused: 3 monitored artists, 1 playlist subscription.");
    expect(within(next).getByTestId("next-reviews")).toHaveTextContent("2 items from this migration need a decision.");
    expect(within(next).getByRole("link", { name: "Review them" })).toHaveAttribute("href", `/migration/reviews?job_id=${job.id}`);
    expect(within(next).getByTestId("next-followup")).toHaveTextContent("5 events were held back while importing: choose the workflows that receive them.");
    expect(within(next).getByRole("link", { name: "Review the follow-up" })).toHaveAttribute("href", "#part-follow-up-automation");
    expect(within(next).getByRole("link", { name: "Start it when you’re ready" })).toHaveAttribute("href", "#part-imported-monitoring");
    // the anchors are the panels below
    expect(await screen.findByRole("heading", { name: "Follow-up automation" })).toHaveAttribute("id", "part-follow-up-automation");
    expect(screen.getByRole("heading", { name: "Imported monitoring" })).toHaveAttribute("id", "part-imported-monitoring");
    // the monitoring preview is read once for both
    expect(fake.sent("GET", `/migration/jobs/${job.id}/monitoring`)).toHaveLength(1);
  });

  it("asks for the follow-up review even when nothing was held back", async () => {
    const job = finished();
    answer(job, { follow: followup({ events: { stored: 0, pending: 0, replayed: 0, not_kept: 0, deferred: {}, suppressed: { "track.liked": 2 } }, event_types: [] }) });
    wrap(<JobDetail id={job.id} />);
    expect(await screen.findByTestId("next-followup")).toHaveTextContent(
      "What this migration imported doesn’t start automatic monitoring or acquisitions until you review the follow-up.",
    );
  });

  it("says when nothing waits", async () => {
    const job = finished({ followup_reviewed_at: AT });
    answer(job, { follow: followup({ reviewed_at: AT, events: { stored: 0, pending: 0, replayed: 0, not_kept: 0, deferred: {}, suppressed: {} } }) });
    wrap(<JobDetail id={job.id} />);
    expect(await screen.findByTestId("next-nothing")).toHaveTextContent("Nothing waits for you");
    expect(screen.queryByTestId("job-next-steps")).not.toBeInTheDocument();
  });

  it("shows only the reviews while the migration runs", async () => {
    const job = jobView({ open_reviews: 1 });
    answer(job);
    wrap(<JobDetail id={job.id} />);
    const waiting = await screen.findByRole("region", { name: "Waiting for your decision" });
    expect(within(waiting).getByTestId("next-reviews")).toHaveTextContent("1 item from this migration needs a decision.");
    expect(within(waiting).queryByTestId("next-followup")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "What to do next" })).not.toBeInTheDocument();
    expect(fake.sent("GET", `/migration/jobs/${job.id}/monitoring`)).toHaveLength(0);
  });

  it("has nothing to say about a preview waiting for approval", async () => {
    const job = jobView({ state: "ready", step: "preview", approved_at: null, waiting_for: "approval" });
    answer(job);
    wrap(<JobDetail id={job.id} />);
    expect(await screen.findByTestId("approval-panel")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "What to do next" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Report" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Roll back" })).not.toBeInTheDocument();
    expect(fake.sent("GET", `/migration/jobs/${job.id}/report`)).toHaveLength(0);
  });
});

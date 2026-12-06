import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { FollowupPreview, MonitoringPreview } from "@/lib/migration/automation";
import { type JobView, PLAYLIST_CONFLICTS, type PlanView } from "@/lib/migration/types";
import { Followup, MonitoringOptions, MonitoringReview, Template } from "./automation";

let permissions = ["migration.use"];
const followup = vi.fn();
const approveFollowup = vi.fn();
const monitoring = vi.fn();
const activateMonitoring = vi.fn();
const qualityAnalysis = vi.fn();
const applyTemplate = vi.fn();
const catalog = vi.fn();
const template = vi.fn();

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("next/link", () => ({ default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} {...rest}>{children}</a> }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/migration/automation", async (original) => {
  const actual = await original<typeof import("@/lib/migration/automation")>();
  return {
    ...actual,
    migrationAutomationApi: {
      followup: (id: string) => followup(id),
      approveFollowup: (id: string, selection: unknown) => approveFollowup(id, selection),
      monitoring: (id: string) => monitoring(id),
      activateMonitoring: (id: string, kinds: unknown) => activateMonitoring(id, kinds),
      qualityAnalysis: (id: string) => qualityAnalysis(id),
      applyTemplate: (id: string, content: unknown, ref?: string) => applyTemplate(id, content, ref),
    },
  };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, registryApi: { ...actual.registryApi, catalog: () => catalog(), template: (id: string, version?: string) => template(id, version) } };
});

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const ID = "0193a2b4-0000-7000-8000-000000000001";
const PLAN = "0193a2b4-0000-7000-8000-000000000002";
const W1 = "0193a2b4-0000-7000-8000-0000000000a1";
const W2 = "0193a2b4-0000-7000-8000-0000000000a2";

function job(over: Partial<JobView> = {}): JobView {
  return {
    id: ID, kind: "import", state: "completed", step: null, waiting_for: null, plan_id: PLAN, source_id: null, owner_id: "me", counters: {},
    preview_at: null, preview_expires_at: null, approved_at: "2026-12-06T10:00:00Z", approved_by_id: "me", started_at: null, finished_at: null,
    created_at: "2026-12-06T10:00:00Z", error: null, automation_policy: { mode: "defer" }, open_reviews: 0, rollback_of_id: null, followup_reviewed_at: null,
    stages: [], ...over,
  };
}

function plan(over: Partial<PlanView> = {}): PlanView {
  return {
    id: PLAN, owner_id: "me", source_id: null, name: "Plex", mode: "simple", wizard_step: null, categories: {}, media_mode: null, matching: {},
    metadata_policy: {}, playlist_conflict: PLAYLIST_CONFLICTS[0], automation_policy: { mode: "suppress" }, sync: {}, state: "draft",
    template_ref: null, cutover_at: null, created_at: "2026-12-06T10:00:00Z", updated_at: "2026-12-06T10:00:00Z", user_mappings: [], ...over,
  };
}

const FOLLOWUP: FollowupPreview = {
  job_id: ID, state: "completed", policy: "defer", finished: true, reviewed_at: null, can_review: true,
  events: { stored: 7, pending: 7, replayed: 0, not_kept: 0, deferred: { "track.liked": 5, "artist.followed": 2 }, suppressed: {} },
  event_types: [
    { event_type: "track.liked", label: "Liked tracks", pending: 5, people: 1 },
    { event_type: "artist.followed", label: "Followed artists", pending: 2, people: 1 },
  ],
  workflows: [
    { id: W1, name: "Liked → playlist", scope: "personal", owner_id: "me", event_types: ["track.liked"], events: 5, can_approve: true, acquires: false, replicates: false, monitors: false, notifies: true, destructive: false },
    { id: W2, name: "Follow → download", scope: "system", owner_id: null, event_types: ["artist.followed"], events: 2, can_approve: true, acquires: true, replicates: false, monitors: false, notifies: false, destructive: false },
  ],
  monitoring: { artists: 3 }, replay_limit: 500, max_deferred: 10000,
};

const MONITORING: MonitoringPreview = {
  job_id: ID, can_activate: true, monitoring_enabled: true, unavailable_reason: null,
  items: { artists: 3, releases: 1, collections: 0, targets: 0, subscriptions: 1, profiles: 1 },
  requests: { first_checks: 5, per_week: 5, per_day: 1, daily_budget: 5000, used_today: 0, estimate: true },
  stagger: { window_hours: 84, per_call: 200, refresh_interval_hours: 168 },
  limits: [{ user_id: "me", active: 9, waiting: 3, maximum: 10, room: 1, over_limit: 2 }],
  acquisition: { automatic: false, acquiring: 0, note: "Automatic acquisition stays off for imported monitoring." },
  profiles: [{ id: W1, name: "Plex: Standard" }], monitored_artists: 9,
};

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  permissions = ["migration.use"];
  for (const mock of [followup, approveFollowup, monitoring, activateMonitoring, qualityAnalysis, applyTemplate, catalog, template]) mock.mockReset();
  followup.mockResolvedValue(FOLLOWUP);
  approveFollowup.mockResolvedValue({ job_id: ID, replayed: 7, remaining: 0, discarded: 0, workflow_ids: [W1, W2], event_types: [], followup_reviewed_at: "2026-12-06T12:00:00Z" });
  monitoring.mockResolvedValue(MONITORING);
  activateMonitoring.mockResolvedValue({
    job_id: ID, activated: { artists: 1, releases: 1, targets: 0, subscriptions: 1, collections: 0 }, limited: 2, failed: [], remaining: 0, window_hours: 84, first_check_at: null, last_check_at: null,
  });
  qualityAnalysis.mockResolvedValue({ job_id: ID, requested: 4, analysis: { files: 4 } });
  catalog.mockResolvedValue({ templates: [] });
});

describe("Followup", () => {
  const Part = Followup.Component;

  it("is shown only for approved imports and syncs", () => {
    expect(Followup.available).toBe(true);
    const { container } = wrap(<Part job={job({ kind: "rollback" })} canManage />);
    expect(container).toBeEmptyDOMElement();
    expect(followup).not.toHaveBeenCalled();
  });

  it("previews the held-back events and replays them only to the chosen workflows", async () => {
    const user = userEvent.setup();
    wrap(<Part job={job()} canManage />);
    expect(await screen.findByText(/7 events held for review/)).toBeInTheDocument();
    expect(screen.getByTestId("migration-followup-gate")).toBeInTheDocument();
    expect(screen.getByText("Downloads music")).toBeInTheDocument();
    expect(screen.getByTestId("migration-followup-monitoring")).toHaveTextContent("3 monitored artists");
    expect(screen.getByTestId("migration-followup-run")).toHaveTextContent("Run on 7 events");
    // no quality.use, no analysis button
    expect(screen.queryByTestId("migration-quality-analysis")).not.toBeInTheDocument();

    await user.click(screen.getByLabelText("Follow → download"));
    expect(screen.getByTestId("migration-followup-run")).toHaveTextContent("Run on 5 events");
    await user.click(screen.getByLabelText("Discard the events no chosen workflow receives"));
    await user.click(screen.getByTestId("migration-followup-run"));
    await waitFor(() => expect(approveFollowup).toHaveBeenCalledWith(ID, { workflow_ids: [W1], discard: true }));
  });

  it("can be marked reviewed without running anything", async () => {
    const user = userEvent.setup();
    wrap(<Part job={job()} canManage />);
    await user.click(await screen.findByTestId("migration-followup-skip"));
    await waitFor(() => expect(approveFollowup).toHaveBeenCalledWith(ID, { workflow_ids: [], discard: false }));
  });

  it("waits for the job to finish, and says when it was reviewed", async () => {
    followup.mockResolvedValue({ ...FOLLOWUP, finished: false, state: "running" });
    const first = wrap(<Part job={job({ state: "running" })} canManage />);
    expect(await screen.findByText("You can review the follow-up once the migration has finished.")).toBeInTheDocument();
    expect(screen.queryByTestId("migration-followup-run")).not.toBeInTheDocument();
    first.unmount();

    followup.mockResolvedValue({ ...FOLLOWUP, reviewed_at: "2026-12-06T12:00:00Z", events: { ...FOLLOWUP.events, pending: 0 } });
    wrap(<Part job={job({ followup_reviewed_at: "2026-12-06T12:00:00Z" })} canManage />);
    expect(await screen.findByTestId("migration-followup-reviewed")).toBeInTheDocument();
    expect(screen.queryByTestId("migration-followup-skip")).not.toBeInTheDocument();
    expect(screen.queryByTestId("migration-followup-run")).not.toBeInTheDocument();
  });

  it("asks Sonara Quality to analyze the imported audio for people with quality.use", async () => {
    permissions = ["migration.use", "quality.use"];
    const user = userEvent.setup();
    wrap(<Part job={job()} canManage />);
    await user.click(await screen.findByTestId("migration-quality-analysis-run"));
    await waitFor(() => expect(qualityAnalysis).toHaveBeenCalledWith(ID));
  });
});

describe("MonitoringReview", () => {
  const Part = MonitoringReview.Component;

  it("is left out until the job stopped", () => {
    const { container } = wrap(<Part job={job({ state: "running" })} canManage />);
    expect(container).toBeEmptyDOMElement();
    expect(monitoring).not.toHaveBeenCalled();
  });

  it("shows what waits, the request estimate and the limits, and starts the chosen kinds", async () => {
    const user = userEvent.setup();
    wrap(<Part job={job()} canManage />);
    expect(await screen.findByTestId("migration-monitoring-items")).toHaveTextContent("3 monitored artists, 1 monitored release, 1 playlist subscription");
    expect(screen.getByTestId("migration-monitoring-requests")).toHaveTextContent("spread over 3 days 12 hours");
    expect(screen.getByTestId("migration-monitoring-over")).toHaveTextContent("You have 3 waiting and room for 1 more");
    expect(screen.getByTestId("migration-monitoring-profiles")).toHaveTextContent("Plex: Standard");
    expect(screen.getByRole("link", { name: "Open collection profiles" })).toHaveAttribute("href", "/collections/profiles");

    await user.click(screen.getByLabelText("1 playlist subscription"));
    await user.click(screen.getByTestId("migration-monitoring-start"));
    await waitFor(() => expect(activateMonitoring).toHaveBeenCalledWith(ID, ["artists", "releases"]));
  });

  it("can't start while monitoring is off on the server", async () => {
    monitoring.mockResolvedValue({ ...MONITORING, can_activate: false, monitoring_enabled: false, unavailable_reason: "Watch monitoring is turned off on this server." });
    wrap(<Part job={job()} canManage />);
    expect(await screen.findByText("Watch monitoring is turned off on this server.")).toBeInTheDocument();
    expect(screen.getByTestId("migration-monitoring-start")).toBeDisabled();
  });

  it("renders nothing when nothing was imported", async () => {
    monitoring.mockResolvedValue({ ...MONITORING, items: { artists: 0, releases: 0, collections: 0, targets: 0, subscriptions: 0, profiles: 0 }, profiles: [] });
    const { container } = wrap(<Part job={job()} canManage />);
    await waitFor(() => expect(monitoring).toHaveBeenCalled());
    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });
});

describe("MonitoringOptions", () => {
  const Part = MonitoringOptions.Component;

  it("covers its four categories and saves follow_artists with the other options", async () => {
    expect([...MonitoringOptions.categories]).toEqual(["collections", "monitoring", "quality_profiles", "automation"]);
    const onChange = vi.fn();
    const user = userEvent.setup();
    wrap(<Part category="monitoring" value={{ keep: 1 }} onChange={onChange} plan={plan()} source={null} canManage />);
    await user.click(screen.getByRole("switch", { name: "Follow every artist from the source" }));
    expect(onChange).toHaveBeenCalledWith({ keep: 1, follow_artists: true });
  });

  it("only explains the categories that have nothing to choose", () => {
    wrap(<Part category="collections" value={{}} onChange={vi.fn()} plan={plan()} source={null} canManage />);
    expect(screen.getByTestId("migration-options-collections")).toHaveTextContent("Collections arrive paused");
    expect(screen.queryByRole("switch")).not.toBeInTheDocument();
  });
});

describe("Template", () => {
  const Part = Template.Component;
  const preset = { format: "sonara-migration-plan", format_version: 1, name: "Plex to Sonara", plan: { categories: {} } };

  it("names the template a plan started from once it's no longer a draft", () => {
    wrap(<Part plan={plan({ state: "ready", template_ref: "io.github.open-sonara.plan.plex-to-sonara@1.0.0" })} source={null} canManage />);
    expect(screen.getByTestId("migration-template-current")).toHaveTextContent("Started from the template io.github.open-sonara.plan.plex-to-sonara (version 1.0.0).");
    expect(catalog).not.toHaveBeenCalled();
  });

  it("applies a plan file, and lists what the server refused", async () => {
    const onSaved = vi.fn();
    applyTemplate.mockResolvedValueOnce(plan({ template_ref: null }));
    wrap(<Part plan={plan()} source={null} canManage onSaved={onSaved} />);
    const input = screen.getByTestId("migration-template-file");
    fireEvent.change(input, { target: { files: [new File([JSON.stringify(preset)], "plex.sonara-migration-plan.json", { type: "application/json" })] } });
    await waitFor(() => expect(applyTemplate).toHaveBeenCalledWith(PLAN, preset, undefined));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());

    applyTemplate.mockRejectedValueOnce(new ApiError({ status: 422, code: "validation_failed", message: "Invalid", details: { fields: { "content.plan.matching.api_key": ["plan templates never hold credentials"] } } }));
    fireEvent.change(input, { target: { files: [new File([JSON.stringify(preset)], "leaky.json", { type: "application/json" })] } });
    expect(await screen.findByTestId("migration-template-problems")).toHaveTextContent("plan.matching.api_key: plan templates never hold credentials");
  });

  it("refuses a file that isn't a plan without calling the server", async () => {
    wrap(<Part plan={plan()} source={null} canManage />);
    fireEvent.change(screen.getByTestId("migration-template-file"), { target: { files: [new File(["{}"], "x.json")] } });
    expect(await screen.findByTestId("migration-template-problems")).toHaveTextContent("isn’t a Sonara migration plan");
    expect(applyTemplate).not.toHaveBeenCalled();
  });

  it("applies a compatible registry template with its reference", async () => {
    catalog.mockResolvedValue({
      templates: [
        { id: "io.github.open-sonara.plan.plex-to-sonara", name: "Plex to Sonara", kind: "migration_plan", compatible: true, latest_compatible: "1.0.0", official: true },
        { id: "io.github.open-sonara.workflow.x", name: "A workflow", kind: "workflow", compatible: true, latest_compatible: "1.0.0", official: true },
        { id: "io.github.open-sonara.plan.future", name: "Future plan", kind: "migration_plan", compatible: false, latest_compatible: null, official: true },
      ],
    });
    template.mockResolvedValue({ id: "io.github.open-sonara.plan.plex-to-sonara", version: "1.0.0", content: preset });
    applyTemplate.mockResolvedValue(plan({ template_ref: "io.github.open-sonara.plan.plex-to-sonara@1.0.0" }));
    const user = userEvent.setup();
    wrap(<Part plan={plan()} source={null} canManage />);
    await user.click(await screen.findByTestId("migration-template-picker"));
    expect(screen.queryByRole("option", { name: /A workflow/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: /Future plan/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("option", { name: "Plex to Sonara (official)" }));
    await user.click(screen.getByTestId("migration-template-apply"));
    await waitFor(() => expect(template).toHaveBeenCalledWith("io.github.open-sonara.plan.plex-to-sonara", "1.0.0"));
    await waitFor(() => expect(applyTemplate).toHaveBeenCalledWith(PLAN, preset, "io.github.open-sonara.plan.plex-to-sonara@1.0.0"));
  });
});

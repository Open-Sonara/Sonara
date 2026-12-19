import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { dimensionColumn, insightsResult, insightsStatus, insightsVocabulary, metricColumn, row, span } from "@/lib/insights/fixtures";
import { useDrafts } from "@/lib/insights/w4/drafts";
import { answerOf, dashboard, PRESETS, recipient, report, reportRun, runSummary } from "@/lib/insights/w4/fixtures";
import { expectAccessible, refusal, renderWithQueries } from "@/lib/insights/w4/testing";
import type { DashboardConfig, Report, ReportReceived, ReportTemplate } from "@/lib/insights/w4/types";
import { MethodologyProvider } from "../methodology";
import { ReportPage } from "./report-page";
import { ReportsPage } from "./reports-page";

let search = "";
const shown = vi.hoisted(() => ({ target: null as unknown }));
// W5's dialog has its own tests: here only what it's asked to share
vi.mock("../share-dialog", () => ({
  ShareButton: ({ target }: { target: object }) => <button onClick={() => (shown.target = target)}>Share</button>,
  ShareDialog: ({ target }: { target: object }) => <div role="dialog" aria-label="Share">{JSON.stringify(target)}</div>,
}));
const { api, reports, dashboards, router, toast, playlists, flow } = vi.hoisted(() => ({
  api: { status: vi.fn(), vocabulary: vi.fn(), methodology: vi.fn(), filters: vi.fn(), job: vi.fn() },
  reports: {
    list: vi.fn(), get: vi.fn(), create: vi.fn(), update: vi.fn(), remove: vi.fn(), duplicate: vi.fn(), templates: vi.fn(), fromTemplate: vi.fn(), file: vi.fn(), importFile: vi.fn(), start: vi.fn(),
    runs: vi.fn(), run: vi.fn(), keepRun: vi.fn(), removeRun: vi.fn(), recipients: vi.fn(), addRecipient: vi.fn(), removeRecipient: vi.fn(), answer: vi.fn(),
  }, // prettier-ignore
  dashboards: { list: vi.fn(), get: vi.fn(), preview: vi.fn(), widgets: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
  playlists: { people: vi.fn() },
  flow: { templates: vi.fn() },
}));
const ME = vi.hoisted(() => ({ id: "me", permissions: ["library.stream", "flow.use", "playlists.create"] }));
vi.mock("sonner", () => ({ toast }));
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/insights/reports/r1", useSearchParams: () => new URLSearchParams(search) }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ME, useAuth: () => ({ user: ME }) }));
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, playlistsApi: { ...actual.playlistsApi, ...playlists } };
});
vi.mock("@/lib/flow/api", async (original) => {
  const actual = await original<typeof import("@/lib/flow/api")>();
  return { ...actual, flowApi: { ...actual.flowApi, ...flow } };
});
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/insights/w4/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/w4/api")>();
  return { ...actual, reportsApi: { ...actual.reportsApi, ...reports }, dashboardsApi: { ...actual.dashboardsApi, ...dashboards } };
});

const received = (over: Partial<ReportReceived> = {}): ReportReceived => ({
  id: "r9",
  name: "From Ana",
  description: "",
  owner: { id: "u1", username: "ana", display_name: "Ana" },
  scope: "personal",
  status: "active",
  added_at: "2026-12-01T08:00:00Z",
  schedule_text: "Weekly on Monday at 07:00 (Europe/Berlin)",
  last_run: runSummary({ id: "run9", report_id: "r9" }),
  ...over,
});
const template = (over: Partial<ReportTemplate> = {}): ReportTemplate => ({ key: "lossless_unheard", name: "Never played", description: "Lossless recordings nobody played.", schedule: { mode: "monthly", time: "06:00", day_of_month: 1 }, available: true, widgets: ["Tracks"], left_out: [], ...over });

beforeEach(() => {
  vi.clearAllMocks();
  search = "";
  useDrafts.setState({ drafts: {} });
  api.status.mockResolvedValue(insightsStatus());
  api.vocabulary.mockResolvedValue(insightsVocabulary());
  api.filters.mockResolvedValue({ items: [] });
  api.job.mockResolvedValue({ percent: 40 });
  reports.list.mockResolvedValue({ items: [report()], received: [], limit: 20 });
  reports.get.mockResolvedValue(report());
  reports.runs.mockResolvedValue({ items: [runSummary()], next_cursor: null });
  reports.templates.mockResolvedValue({ items: [template()] });
  reports.recipients.mockResolvedValue({ items: [recipient()], limit: 50 });
  dashboards.list.mockResolvedValue({ items: [dashboard()], limit: 12 });
  dashboards.get.mockResolvedValue(dashboard());
  dashboards.widgets.mockResolvedValue({ items: PRESETS });
  dashboards.preview.mockImplementation(async (config: DashboardConfig) => ({ dashboard_id: null, version: 0, period: span(), waiting: [], widgets: config.sections[0].widgets.map((w) => answerOf(w.id)) }));
  flow.templates.mockResolvedValue({ items: [] });
});

const page = (node = <ReportPage id="r1" />) => renderWithQueries(<MethodologyProvider>{node}</MethodologyProvider>);

describe("All reports", () => {
  it("says when each is made next, how the last one went, and whose the others are", async () => {
    reports.list.mockResolvedValue({
      items: [
        report(),
        report({ id: "r2", name: "Server", scope: "administrative", schedule: null, next_run_at: null, last_good_run: null, last_run: runSummary({ id: "x", status: "failed" }), last_error: { code: "too_slow", message: "Counting it took too long.", advice: "Choose a shorter period.", at: "2026-12-14T07:00:00Z" } }),
        report({ id: "r3", name: "Off", enabled: false, next_run_at: null }),
      ],
      received: [received()],
      limit: 20,
    });
    page(<ReportsPage />);
    const [weekly, server, off] = await screen.findAllByTestId("report-row");
    expect(weekly).toHaveTextContent(/Every Monday at 07:00\. Next: .*2026/);
    expect(within(weekly).getByRole("link", { name: "Last week" })).toHaveAttribute("href", "/insights/reports/r1?run=run1");
    expect(server).toHaveTextContent("Administrative");
    expect(server).toHaveTextContent("Counting it took too long. Choose a shorter period.");
    expect(server).toHaveTextContent("Made when you ask for it");
    expect(off).toHaveTextContent("Turned off. Otherwise: Every Monday at 07:00");
    const other = screen.getByTestId("report-received");
    expect(other).toHaveTextContent("From Ana");
    await userEvent.click(within(other).getByRole("button", { name: "Don’t get it any more: “From Ana”" }));
    expect(reports.answer).toHaveBeenCalledWith("r9", false);
    await expectAccessible(screen.getByTestId("reports-page"));
  });
  it("without any says what a report is for, and offers templates with their own times", async () => {
    reports.list.mockResolvedValue({ items: [], received: [], limit: 20 });
    reports.runs.mockResolvedValue({ items: [], next_cursor: null });
    reports.templates.mockResolvedValue({ items: [template(), template({ key: "b", name: "Blend artists", available: false })] });
    reports.fromTemplate.mockResolvedValue({ report: report({ id: "new" }), left_out: [] });
    page(<ReportsPage />);
    expect(await screen.findByText("No reports yet")).toBeInTheDocument();
    expect(await screen.findByText(/Not possible here yet.*Blend artists/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Use “Never played”" }));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("On day 1 of every month at 06:00");
    await userEvent.click(within(dialog).getByRole("switch", { name: /Make it by itself/ }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Make the report" }));
    expect(reports.fromTemplate).toHaveBeenCalledWith({ template: "lossless_unheard", name: "Never played", scheduled: false });
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/insights/reports/new"));
  });
  it("makes one of a dashboard", async () => {
    reports.create.mockResolvedValue(report({ id: "new" }));
    page(<ReportsPage />);
    await userEvent.click(await screen.findByTestId("reports-new"));
    await userEvent.click(screen.getByTestId("report-new-next"));
    expect(screen.getByText("Give it a name.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Name"), "Copy");
    await userEvent.click(screen.getByRole("combobox", { name: "What is in it" }));
    await userEvent.click(await screen.findByRole("option", { name: dashboard().name }));
    await userEvent.click(screen.getByTestId("report-new-next"));
    await waitFor(() => expect(reports.create).toHaveBeenCalledWith({ name: "Copy", config: { widgets: dashboard().config.sections[0].widgets } }));
    expect(useDrafts.getState().drafts).toEqual({});
  });
  it("shows Flow's templates about Insights, and nothing when there are none", async () => {
    const flowTemplate = { id: "t1", name: "Playlist of a report", description: "Every month.", source: "official", tags: ["insights"], requires: { permissions: [], modules: [] }, signed: true };
    flow.templates.mockResolvedValue({ items: [flowTemplate, { ...flowTemplate, id: "t2", name: "Something else", tags: ["library"] }] });
    page(<ReportsPage />);
    const section = await screen.findByTestId("report-flow-templates");
    expect(section).toHaveTextContent("Playlist of a report");
    expect(section).not.toHaveTextContent("Something else");
    expect(within(section).getByRole("link")).toHaveAttribute("href", "/flow/templates?q=insights");
  });
  it("can be read but not changed without the permission", async () => {
    api.status.mockResolvedValue(insightsStatus({ can_create: false }));
    page(<ReportsPage />);
    await screen.findByTestId("report-row");
    expect(screen.queryByTestId("reports-new")).toBeNull();
    expect(screen.queryByText("Start from a template")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "More about “Weekly listening”" }));
    expect((await screen.findAllByRole("menuitem")).map((i) => i.textContent)).toEqual(["Open", "Save its setup to share"]);
  });
});

describe("One report", () => {
  it("says when, for whom and what, and makes one now", async () => {
    reports.get.mockResolvedValue(report({ recipients: 1 }));
    reports.start.mockResolvedValue({ run: runSummary({ id: "run2", status: "queued" }), job: null, created: true });
    page();
    expect(await screen.findByTestId("report-schedule")).toHaveTextContent("Every Monday at 07:00.");
    expect(within(screen.getByRole("list", { name: "Next" })).getAllByRole("listitem")).toHaveLength(3);
    expect(await screen.findByText("Ben")).toBeInTheDocument();
    expect(screen.getByTestId("report-contents")).toHaveTextContent("About what had just ended when it’s made, so now last week.");
    await expectAccessible(screen.getByTestId("report-page"));
    await userEvent.click(screen.getByTestId("report-start"));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Only you get this one.");
    await userEvent.click(within(dialog).getByRole("switch"));
    await userEvent.click(screen.getByTestId("report-start-confirm"));
    expect(reports.start).toHaveBeenCalledWith("r1", { deliver: true, notify: false });
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/insights/reports/r1?run=run2"));
  });
  it("is shared as it was last made, or as its setup when it never was; an earlier one from the list", async () => {
    const view = page();
    await userEvent.click(await screen.findByRole("button", { name: "Share" }));
    expect(shown.target).toEqual({ kind: "report", name: "Weekly listening", runId: "run1", reportId: "r1" });
    await userEvent.click((await screen.findAllByTestId("run-menu"))[0]);
    await userEvent.click(await screen.findByRole("menuitem", { name: "Share" }));
    expect(JSON.parse(screen.getByRole("dialog", { name: "Share" }).textContent!)).toEqual({ kind: "report", name: "Weekly listening", runId: "run1", reportId: "r1" });
    view.unmount();
    reports.get.mockResolvedValue(report({ last_good_run: null, last_run: null }));
    reports.runs.mockResolvedValue({ items: [], next_cursor: null });
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Share" }));
    expect(shown.target).toMatchObject({ runId: null, reportId: "r1" });
  });
  it("says what went wrong and what helps", async () => {
    reports.get.mockResolvedValue(report({ last_run: runSummary({ id: "bad", status: "failed" }), last_error: { code: "too_slow", message: "Counting it took too long.", advice: "Choose a shorter period.", at: "2026-12-14T07:00:00Z" } }));
    page();
    const problem = await screen.findByTestId("report-problem");
    expect(problem).toHaveTextContent("Counting it took too long.Choose a shorter period.");
    expect(within(problem).getByRole("link", { name: "Last week" })).toHaveAttribute("href", "/insights/reports/r1?run=run1");
    expect(await within(problem).findByRole("button", { name: "Make it again" })).toBeEnabled();
  });
  it("changes when it's made, with the next times, and says what is wrong with a choice", async () => {
    reports.update.mockImplementation(async (_: string, body: Partial<Report>) => report({ schedule: body.schedule, version: 4 }));
    page();
    await userEvent.click(await screen.findByTestId("report-change-schedule"));
    const dialog = screen.getByRole("dialog");
    expect(within(screen.getByTestId("schedule-next")).getAllByRole("listitem")).toHaveLength(3);
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "Monday" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(within(dialog).getByText("Choose at least one day.")).toBeInTheDocument();
    expect(reports.update).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "Friday" }));
    await expectAccessible(dialog);
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(reports.update).toHaveBeenCalledWith("r1", { version: 3, schedule: { mode: "weekly", time: "07:00", days: ["fri"] }, enabled: true }));
    expect(await screen.findByText("Every Friday at 07:00.")).toBeInTheDocument();
  });
  it("says the rule where people are added, and why somebody can't get it", async () => {
    playlists.people.mockResolvedValue({ items: [{ id: "u3", username: "cy", display_name: "Cy" }] });
    reports.addRecipient.mockRejectedValueOnce(Object.assign(refusal(422, "validation_error", { fields: { user_id: ["can't see the numbers in this report"] } })));
    const cy = recipient({ user: { id: "u3", username: "cy", display_name: "Cy" } });
    let list = [recipient()];
    const now = async () => ({ items: list, limit: 50 });
    reports.recipients.mockImplementation(now);
    reports.addRecipient.mockImplementationOnce(() => ((list = [...list, cy]), now()));
    reports.removeRecipient.mockImplementation((_: string, who: string) => ((list = list.filter((r) => r.user.id !== who)), now()));
    page();
    await userEvent.click(await screen.findByTestId("report-change-recipients"));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByTestId("report-recipients-rule")).toHaveTextContent("They never read your own numbers");
    await userEvent.type(within(dialog).getByLabelText("Add somebody"), "cy");
    await userEvent.click(await within(dialog).findByRole("button", { name: /Cy/ }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Cy");
    await userEvent.click(within(dialog).getByRole("button", { name: /Cy@cy/ }));
    expect(await within(dialog).findByRole("button", { name: "Don’t send it to Cy any more" })).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Don’t send it to Ben any more" }));
    await waitFor(() => expect(within(dialog).queryByRole("button", { name: /to Ben any more/ })).toBeNull());
    expect(reports.removeRecipient).toHaveBeenCalledWith("r1", "u2");
    expect(within(dialog).getByLabelText("Add somebody")).toHaveFocus();
  });
  it("keeps somebody who declined in the list, without sending it again", async () => {
    reports.recipients.mockResolvedValue({ items: [recipient({ status: "declined" })], limit: 50 });
    page();
    await userEvent.click(await screen.findByTestId("report-change-recipients"));
    expect(await screen.findByText("Declined it, so nothing is sent")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /to Ben any more/ })).toBeNull();
  });
  it("says how to get mail, and which files are made", async () => {
    reports.update.mockResolvedValue(report({ formats: ["pdf"], version: 4 }));
    page();
    await userEvent.click(await screen.findByTestId("report-change-delivery"));
    expect(screen.getByTestId("report-mail-hint")).toHaveTextContent("Sonara doesn’t send mail.");
    await userEvent.click(screen.getByRole("checkbox", { name: /PDF/ }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(reports.update).toHaveBeenCalledWith("r1", expect.objectContaining({ version: 3, formats: ["pdf"] })));
  });
  it("is changed as a whole, and asks when somebody saved it elsewhere", async () => {
    reports.get.mockResolvedValue(report({ config: { widgets: [{ id: "a", type: "stat", title: "", preset: "plays" }, { id: "b", type: "text", title: "Notes", options: { text: "Words" } }] }, titles: { a: "Plays" } }));
    reports.update.mockRejectedValueOnce(refusal(409, "conflict", { current_version: 5 }));
    page();
    await userEvent.click(await screen.findByTestId("report-edit"));
    const bar = screen.getByRole("group", { name: "Changing the report" });
    expect(within(bar).queryByTestId("dashboard-add-section")).toBeNull();
    await userEvent.click(await screen.findByRole("button", { name: /Remove “Plays”/ }));
    await userEvent.click(within(bar).getByRole("button", { name: "Save" }));
    const dialog = await screen.findByRole("dialog", { name: "Saved somewhere else" });
    expect(reports.update).toHaveBeenCalledWith("r1", { version: 3, config: { widgets: [expect.objectContaining({ id: "b" })] } });
    reports.get.mockResolvedValue(report({ version: 5, name: "Renamed" }));
    reports.update.mockResolvedValueOnce(report({ version: 6, name: "Renamed" }));
    await userEvent.click(within(dialog).getByRole("button", { name: /Mine/ }));
    expect(await screen.findByRole("heading", { name: "Renamed" })).toBeInTheDocument();
    expect(reports.update).toHaveBeenLastCalledWith("r1", { version: 5, config: { widgets: [expect.objectContaining({ id: "b" })] } });
    expect(useDrafts.getState().drafts).toEqual({});
  });
  it("needs a widget", async () => {
    page();
    await userEvent.click(await screen.findByTestId("report-edit"));
    await userEvent.click(await screen.findByRole("button", { name: /Remove “/ }));
    await userEvent.click(within(screen.getByRole("group", { name: "Changing the report" })).getByRole("button", { name: "Save" }));
    expect(screen.getByRole("alert")).toHaveTextContent("A report needs at least one widget.");
    expect(reports.update).not.toHaveBeenCalled();
  });
  it("from somebody else shows what one got, and can be declined", async () => {
    reports.get.mockRejectedValue(refusal(404, "not_found"));
    reports.list.mockResolvedValue({ items: [], received: [received()], limit: 20 });
    page(<ReportPage id="r9" />);
    expect(await screen.findByTestId("report-received-page")).toHaveTextContent("From Ana");
    await userEvent.click(screen.getByRole("button", { name: "Don’t get it any more" }));
    expect(reports.answer).toHaveBeenCalledWith("r9", false);
  });
  it("that isn't there says so", async () => {
    reports.get.mockRejectedValue(refusal(404, "not_found"));
    page(<ReportPage id="gone" />);
    expect(await screen.findByText("This report isn’t there")).toBeInTheDocument();
  });
});

describe("One that was made", () => {
  beforeEach(() => {
    search = "run=run1";
  });

  it("reads as a document, and says what others read of it", async () => {
    reports.run.mockResolvedValue(
      reportRun({
        for_others: { open: true, left_out: [{ widget: "b", title: "Ratings", code: "personal", message: "It rests on your ratings." }], hidden: ["What you played in private sessions."] },
        warnings: [{ widget: "c", title: "Too much", code: "too_slow", message: "Counting it took too long." }] as never,
        current_calculation_version: 2,
      }),
    );
    page();
    const run = await screen.findByTestId("report-document");
    expect(run).toHaveAttribute("data-print-root");
    expect(within(run).getByRole("heading", { level: 2, name: "Weekly listening" })).toBeInTheDocument();
    expect(await within(run).findByText("139 plays")).toBeInTheDocument();
    const others = screen.getByTestId("run-for-others");
    expect(others).toHaveTextContent("Ratings: It rests on your ratings.");
    expect(others).toHaveTextContent("What you played in private sessions.");
    expect(screen.getByTestId("run-warnings")).toHaveTextContent("One part couldn’t be made. The others are right.Too much: Counting it took too long.");
    expect(screen.getByTestId("run-older-count")).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Weekly listening" })).toHaveAttribute("href", "/insights/reports/r1");
    await expectAccessible(run);
  });
  it("says when others can't open it any more", async () => {
    reports.run.mockResolvedValue(reportRun({ for_others: { open: false, left_out: [], hidden: [] } }));
    page();
    expect(await screen.findByTestId("run-for-others")).toHaveTextContent("Nobody else can open this one any more: you hid or deleted something since that it still counts. The next one is right again.");
  });
  it("from somebody else says whose numbers they are, also when nothing can be shown", async () => {
    reports.get.mockRejectedValue(refusal(404, "not_found"));
    const theirs = { own: false, owner: { id: "u1", username: "ana", display_name: "Ana" } };
    reports.run.mockResolvedValue(reportRun(theirs));
    const view = page();
    expect(await screen.findByTestId("run-from-other")).toHaveTextContent("These are numbers of Ana as others may see them");
    expect(screen.queryByRole("button", { name: "Share" })).toBeNull();
    view.unmount();
    reports.run.mockResolvedValue(reportRun({ ...theirs, widgets: [] }));
    page();
    expect(await screen.findByText("Nothing in this one can be shown to others")).toBeInTheDocument();
    expect(screen.queryByTestId("run-print")).toBeNull();
  });
  it("makes a playlist only of a list of tracks", async () => {
    const tracks = answerOf("a", { type: "table", title: "Top tracks", result: insightsResult({ columns: [dimensionColumn("track", "Track", { entity: "track" }), metricColumn("plays", "Plays")], rows: [row({ track: ["t1", "One"] }, { plays: 3 })] }) });
    reports.run.mockResolvedValue(reportRun({ widgets: [{ ...tracks, size: null, text: null, note: null, metric: null }] }));
    page();
    await userEvent.click(await screen.findByRole("button", { name: "More about “Top tracks”" }));
    expect(await screen.findByRole("menuitem", { name: /playlist/i })).toBeInTheDocument();
  });
  it("says how far it is, and what went wrong", async () => {
    reports.run.mockResolvedValue(reportRun({ status: "running", widgets: [], sections: [], job_id: "j1" }));
    const view = page();
    const making = await screen.findByTestId("run-making");
    await waitFor(() => expect(within(making).getByRole("progressbar")).toHaveAttribute("aria-valuenow", "40"));
    view.unmount();
    reports.run.mockResolvedValue(reportRun({ status: "failed", widgets: [], sections: [], error: { code: "too_slow", message: "Counting it took too long.", advice: "Choose a shorter period.", at: "2026-12-14T07:00:00Z" } as never }));
    page();
    expect(await screen.findByTestId("report-problem")).toHaveTextContent("Choose a shorter period.");
    expect(screen.getByRole("button", { name: "Make it again" })).toBeInTheDocument();
  });
  it("is kept or deleted", async () => {
    reports.run.mockResolvedValue(reportRun());
    reports.keepRun.mockResolvedValue(runSummary({ keep: true }));
    page();
    expect(await screen.findByRole("button", { name: "Share" })).toBeInTheDocument();
    await userEvent.click(await screen.findByTestId("run-menu"));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Always keep this one" }));
    await waitFor(() => expect(reports.keepRun).toHaveBeenCalledWith("run1", true));
    await userEvent.click(screen.getByTestId("run-menu"));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }));
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(reports.removeRun).toHaveBeenCalledWith("run1"));
    expect(router.replace).toHaveBeenCalledWith("/insights/reports/r1");
  });
  it("taken back meanwhile doesn't stay on the page", async () => {
    reports.run.mockResolvedValueOnce(reportRun());
    const { client } = page();
    await screen.findByTestId("report-document");
    reports.run.mockRejectedValue(refusal(404, "not_found"));
    await client.invalidateQueries();
    expect(await screen.findByText("This report isn’t there")).toBeInTheDocument();
    expect(screen.queryByTestId("report-document")).toBeNull();
  });
});

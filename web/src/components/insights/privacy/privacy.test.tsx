import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { insightsPreferences, serverSettings } from "@/lib/insights/fixtures";
import type { AnalyticsDeletion, HistoryDeletion, Retention, RetentionFound, RetentionKey, RetentionPreview } from "@/lib/insights/w5/deleting";
import type { InsightsJob } from "@/lib/insights/types";
import { InsightsSettingsPage } from "../settings/settings-page";
import { type Call, keptOffline, serve, show, violations } from "../sharing/test-server";
import { AnalyticsData } from "./analytics-data";
import { ChoosePlays } from "./choose-plays";
import { KeptHowLong } from "./kept";

const ARTIST = "8507c08c-d274-3274-878f-b97302e42cf8";
const SESSION = "59e6bb0d-b4d0-4c9f-8a9a-717e43e3fd93";
let search = "";
let permissions = ["library.stream"];

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(search) }));
vi.mock("@/lib/auth/auth-provider", () => {
  const me = () => ({ id: "me", permissions });
  return { useCurrentUser: me, useAuth: () => ({ user: me(), preferences: { timezone: "Europe/Berlin" } }) };
});
vi.mock("../extensions/extensions-page", () => ({ ModulesSection: () => null })); // its own tests: ../extensions

const deletion = (changes: Partial<HistoryDeletion> = {}): HistoryDeletion => ({
  preview: true,
  events: 3,
  plays: 3,
  listened_ms: 540_000,
  recordings: 1,
  first_day: "2026-03-01",
  last_day: "2026-03-02",
  summarized: 0,
  imported_totals: 0,
  also: [
    { code: "achievements", count: 2, text: "2 achievements from that time" },
    { code: "shares", count: 0, text: "0 things you shared from Insights" },
  ],
  stays: [{ code: "summarized_stay", count: 3, text: "3 older plays are summarized, so they stay." }],
  backups: "No recovery point made before the deletion holds a copy.",
  downloaded_files: "Files that were downloaded can’t be taken back.",
  ...changes,
});
const refusal = (status: number, details: object | null, message = "No.", code = status === 404 ? "not_found" : "conflict") => new ApiError({ status, code, message, details: details as Record<string, unknown> });

const plays = (changes: object = {}) => ({
  "GET /insights/preferences": insightsPreferences(),
  "GET /me/history/imported": { preferences: {}, sources: [{ id: ARTIST, name: "Spotify", adapter: "spotify", events: 400, play_counts: 20, excluded: false }], events_without_source: 0 },
  "GET /devices": { items: [{ id: "k1", name: "Kitchen", device_type: "browser", last_active_at: "2026-12-18T10:00:00Z" }] },
  "POST /insights/query": {
    rows: [
      { keys: { client: { id: "d:k1", label: "Kitchen", detail: null } }, values: { starts: { value: 59 } } },
      { keys: { client: { id: "l:Old laptop", label: "Old laptop", detail: null } }, values: { starts: { value: 1 } } },
      { keys: { client: { id: "c:subsonic:DSub", label: "DSub", detail: "Subsonic app" } }, values: { starts: { value: 2 } } },
    ],
  },
  "GET /me/history/preview": deletion(),
  [`GET /artists/${ARTIST}`]: { id: ARTIST, name: "فيروز" },
  ...changes,
});
const asked = (calls: Call[]) => Object.fromEntries([...new Set(calls.at(-1)!.query.keys())].map((key) => [key, calls.at(-1)!.query.getAll(key)]));
const openChooser = () => userEvent.click(screen.getByTestId("choose-plays-open"));

beforeEach(() => {
  search = "";
  permissions = ["library.stream"];
  window.location.hash = "";
  Element.prototype.scrollIntoView ??= () => undefined;
});

describe("choosing plays to delete", () => {
  it("asks nothing of the server before something is chosen: that would be everything", async () => {
    const { made } = serve(plays());
    show(<ChoosePlays />);
    expect(screen.queryByTestId("choose-from")).toBeNull();
    await openChooser();
    expect(screen.getByTestId("deletion-outcome")).toHaveTextContent("Choose something above to see what would go.");
    await new Promise((r) => setTimeout(r, 500));
    expect(made("GET", "/me/history/preview")).toHaveLength(0);
    expect(await violations()).toEqual([]);
  });

  it("shows what would go and what stays, asks with the number, and deletes exactly that", async () => {
    const { made, now } = serve(plays({ "DELETE /me/history": deletion({ preview: false }) }));
    const { client } = show(<ChoosePlays />);
    const stale = vi.spyOn(client, "invalidateQueries");
    const offline = await keptOffline(client);
    await openChooser();
    fireEvent.change(screen.getByTestId("choose-from"), { target: { value: "2026-03-01" } });
    await userEvent.click(screen.getByTestId("choose-devices"));
    const list = await screen.findByRole("listbox", { name: "Devices" });
    expect(await within(list).findByText(/^59 plays, last used Dec 18, 2026, /)).toBeInTheDocument();
    expect(within(list).getByText("1 play, no longer one of your devices")).toBeInTheDocument();
    expect(within(list).queryByText("DSub")).toBeNull(); // an app
    await userEvent.click(within(list).getByText("Old laptop"));
    await userEvent.keyboard("{Escape}");

    const preview = await screen.findByTestId("deletion-preview");
    await waitFor(() => expect(preview).toHaveAttribute("aria-busy", "false"));
    expect(asked(made("GET", "/me/history/preview"))).toEqual({ first_day: ["2026-03-01"], devices: ["l:Old laptop"] });
    expect(preview).toHaveTextContent("3 plays would go");
    expect(preview).toHaveTextContent("9 min of listening, 1 song · Mar 1, 2026 to Mar 2, 2026");
    expect(preview).toHaveTextContent("2 achievements from that time");
    expect(preview).not.toHaveTextContent("0 things");
    for (const said of ["3 older plays are summarized, so they stay.", "No recovery point made before the deletion holds a copy.", "Files that were downloaded can’t be taken back."]) expect(within(preview).getByTestId("what-stays")).toHaveTextContent(said);
    expect(await violations()).toEqual([]);

    await userEvent.click(screen.getByTestId("delete-chosen"));
    const dialog = screen.getByRole("alertdialog", { name: "Delete 3 plays?" });
    expect(dialog).toHaveTextContent("This can’t be undone.");
    expect(dialog).toHaveTextContent("When:From Mar 1, 2026 on");
    expect(dialog).toHaveTextContent("Devices:Old laptop");
    expect(await violations()).toEqual([]);
    now({ "GET /me/history/preview": deletion({ events: 0 }) });
    expect(offline()).toBe(true);
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete 3 plays" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(offline()).toBe(false); // it had the deleted plays in it
    expect(asked(made("DELETE", "/me/history"))).toEqual({ first_day: ["2026-03-01"], devices: ["l:Old laptop"], confirm: ["3"] });
    expect(screen.getByTestId("deletion-outcome")).toHaveTextContent("3 plays deleted.");
    expect(screen.getByTestId("deletion-outcome")).toHaveFocus(); // the button that asked is gone
    expect(screen.getByTestId("choose-from")).toHaveValue("");
    expect(stale.mock.calls.map(([filter]) => filter?.queryKey)).toEqual(expect.arrayContaining([["history"], ["statistics"], ["insights"], ["timemachine"], ["blends"]]));
  });

  it("shows the new preview when there is more by then, and deletes only what was shown", async () => {
    search = `artist=${ARTIST}&from=2026-03-01&to=2026-03-02`;
    const { made, now } = serve(plays({ "DELETE /me/history": refusal(409, { reason: "changed", events: 4 }) }));
    show(<ChoosePlays />);
    await waitFor(() => expect(screen.getByTestId("delete-chosen")).toBeEnabled());
    expect(asked(made("GET", "/me/history/preview"))).toEqual({ first_day: ["2026-03-01"], last_day: ["2026-03-02"], artists: [ARTIST] });
    expect(await screen.findByRole("list", { name: "Artists: chosen" })).toHaveTextContent("فيروز"); // an address has only the id
    await userEvent.click(screen.getByTestId("delete-chosen"));
    now({ "GET /me/history/preview": deletion({ events: 4 }) });
    await userEvent.click(screen.getByRole("button", { name: "Delete 3 plays" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Delete 4 plays?" });
    expect(within(dialog).getByRole("alert")).toHaveTextContent("There are more plays now than you were shown. This is what would go.");
    now({ "DELETE /me/history": deletion({ events: 4, preview: false }) });
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete 4 plays" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(made("DELETE", "/me/history").map((c) => c.query.get("confirm"))).toEqual(["3", "4"]);
  });

  it("keeps the question open when it's refused, and says so there", async () => {
    search = `artist=${ARTIST}`;
    serve(plays({ "DELETE /me/history": refusal(409, {}, "The disk is full.", "protection_blocked") }));
    show(<ChoosePlays />);
    await waitFor(() => expect(screen.getByTestId("delete-chosen")).toBeEnabled());
    await userEvent.click(screen.getByTestId("delete-chosen"));
    await userEvent.click(screen.getByTestId("delete-chosen-dialog-confirm"));
    expect(await screen.findByRole("alert")).toHaveTextContent("The disk is full. Nothing was deleted or changed.");
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByTestId("delete-chosen")).toHaveFocus();
  });

  it("takes times as the person's clock shows them, and doesn't ask with ones that can't be right", async () => {
    const { made } = serve(plays());
    show(<ChoosePlays />);
    await openChooser();
    fireEvent.change(screen.getByTestId("choose-to"), { target: { value: "2026-03-02" } });
    await userEvent.click(screen.getByRole("checkbox", { name: "With times of day (Europe/Berlin)" }));
    expect(screen.getByTestId("choose-to")).toHaveValue("2026-03-03T00:00");
    fireEvent.change(screen.getByTestId("choose-from"), { target: { value: "2026-03-02T19:30" } });
    await waitFor(() => expect(made("GET", "/me/history/preview")).toHaveLength(1));
    expect(asked(made("GET", "/me/history/preview"))).toEqual({ since: ["2026-03-02T18:30:00.000Z"], until: ["2026-03-02T23:00:00.000Z"] });
    fireEvent.change(screen.getByTestId("choose-from"), { target: { value: "2026-03-04T19:30" } });
    expect(screen.getByLabelText("Until")).toHaveAccessibleDescription("This is before the beginning.");
    expect(screen.getByTestId("deletion-outcome")).toHaveTextContent("What would go is counted once the days are right.");
    expect(screen.queryByTestId("delete-chosen")).toBeNull();
  });

  it("offers nothing to delete when no play matches", async () => {
    search = "app=desktop";
    serve(plays({ "GET /me/history/preview": deletion({ events: 0, plays: 0, listened_ms: 0, recordings: 0, first_day: null, last_day: null, also: [] }) }));
    show(<ChoosePlays />);
    expect(await screen.findByText("None of your plays match this")).toBeInTheDocument();
    expect(screen.getByTestId("what-stays")).toHaveTextContent("3 older plays are summarized"); // why
    expect(screen.queryByText(/recovery point/)).toBeNull();
    expect(screen.queryByTestId("delete-chosen")).toBeNull();
  });

  it("says when the plays of a session aren't kept one by one any more", async () => {
    search = `session=${SESSION}`;
    const gone = refusal(404, { reason: "summarized" }, "The single plays of this session aren't kept any more.");
    serve(plays({ "GET /me/history/preview": gone, [`GET /insights/sessions/${SESSION}`]: gone }));
    show(<ChoosePlays />);
    await waitFor(() => expect(screen.getByTestId("deletion-outcome")).toHaveTextContent("The single plays of this session aren't kept any more. Take the session out of your choice, or choose the day it was on instead."));
    await userEvent.click(screen.getByRole("button", { name: "Leave out A listening session" }));
    expect(screen.getByTestId("choose-sessions")).toHaveFocus();
  });

  it("works while Insights is off, with the devices of the settings", async () => {
    window.location.hash = "#choose-plays";
    const { made } = serve(plays({ "GET /insights/preferences": insightsPreferences({ available: false }) }));
    show(<ChoosePlays />);
    await userEvent.click(screen.getByTestId("choose-devices"));
    const list = await screen.findByRole("listbox", { name: "Devices" });
    expect(await within(list).findByText("Kitchen")).toBeInTheDocument();
    expect(within(list).getByText(/^Last used Dec 18, 2026, /)).toBeInTheDocument();
    await userEvent.click(within(list).getByText("Kitchen"));
    await userEvent.keyboard("{Escape}");
    expect(await screen.findByText("3 plays would go")).toBeInTheDocument();
    expect(made("POST", "/insights/query")).toHaveLength(0);
    expect(screen.queryByTestId("choose-sessions")).toBeNull();
  });
});

describe("deleting all analytics", () => {
  const analytics = (changes: Partial<AnalyticsDeletion> = {}): AnalyticsDeletion => ({
    preview: true,
    dashboards: false,
    also: [{ code: "achievements", count: 2, text: "2 achievements" }],
    stays: [{ code: "history_stays", count: null, text: "Your listening history stays." }],
    backups: "No recovery point.",
    downloaded_files: "Files stay where they are.",
    ...changes,
  });

  it("says what goes and stays, with or without what somebody built, and that achievements come back", async () => {
    const answer = (call: Call) => (call.query.get("dashboards") === "true" ? analytics({ dashboards: true, also: [{ code: "dashboards", count: 3, text: "3 dashboards, reports, saved filters and card designs" }] }) : analytics());
    const { made } = serve({ "GET /insights/preferences": insightsPreferences({ achievements: true }), "GET /insights/data/deletion": answer, "DELETE /insights/data": answer });
    const { client } = show(<AnalyticsData />);
    const offline = await keptOffline(client);
    await userEvent.click(screen.getByTestId("delete-analytics"));
    const dialog = screen.getByRole("alertdialog", { name: "Delete all your analytics?" });
    expect(await within(dialog).findByText("2 achievements")).toBeInTheDocument();
    expect(dialog).toHaveTextContent("Your listening history stays.");
    expect(within(dialog).getByText("Afterwards").nextSibling).toHaveTextContent("Achievements come back with the next count");
    expect(await violations()).toEqual([]);
    await userEvent.click(within(dialog).getByRole("checkbox", { name: /Also what I built/ }));
    expect(await within(dialog).findByText("3 dashboards, reports, saved filters and card designs")).toBeInTheDocument();
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Delete all my analytics" })).toBeEnabled());
    expect(offline()).toBe(true);
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete all my analytics" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(offline()).toBe(false);
    expect(made("DELETE", "/insights/data").map((c) => c.query.get("dashboards"))).toEqual(["true"]);
    expect(screen.getByTestId("delete-analytics")).toHaveFocus();
  });

  it("doesn't speak of achievements to people who turned them off, and can't be confirmed unseen", async () => {
    serve({ "GET /insights/preferences": insightsPreferences({ achievements: false }), "GET /insights/data/deletion": refusal(500, null, "Broken.", "internal_error") });
    show(<AnalyticsData />);
    await userEvent.click(screen.getByTestId("delete-analytics"));
    expect(await screen.findByText("Couldn’t look up what would go")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete all my analytics" })).toBeDisabled();
    expect(screen.queryByText(/Achievements come back/)).toBeNull();
  });
});

const rule = (key: RetentionKey, label: string, days: number | null, more: Partial<RetentionFound> = {}) => ({ key, label, days, after: [], stays: "", ...more });

describe("how long it's kept", () => {
  const kept = (changes: Partial<Retention> = {}): Retention => ({
    rules: [rule("raw_plays", "Single plays", 500, { after: ["the list of single plays"], stays: "Every number stays what it is." }), rule("transfers", "Traffic per person", null, { after: ["traffic per person and device"] }), rule("exports", "Exported files", 1, { stays: "They can be made again." })],
    mine: { summarized_before: "2025-08-01", details_before: null },
    may_change: false,
    ...changes,
  });

  it("is said to everybody, with what ended for them", async () => {
    serve({ "GET /insights/preferences": insightsPreferences(), "GET /insights/retention": kept() });
    show(<KeptHowLong />);
    const plays = await screen.findByTestId("kept-raw_plays");
    expect(plays).toHaveTextContent("500 days");
    expect(plays).toHaveTextContent("the list of single plays");
    expect(screen.getByTestId("kept-transfers")).toHaveTextContent(/^Traffic per personFor good$/); // nothing is ever older
    expect(screen.getByTestId("kept-exports")).toHaveTextContent("1 day");
    expect(screen.getByTestId("kept-mine")).toHaveTextContent("Your plays from before Aug 1, 2025 are only kept as sums per day.");
    expect(screen.queryByRole("link", { name: "Change these limits" })).toBeNull();
    expect(await violations()).toEqual([]);
  });

  it("leads administrators to the limits, and is left out while Insights is off", async () => {
    const { now } = serve({ "GET /insights/preferences": insightsPreferences(), "GET /insights/retention": kept({ may_change: true, mine: { summarized_before: null, details_before: null } }) });
    const { unmount } = show(<KeptHowLong />);
    expect(await screen.findByRole("link", { name: "Change these limits" })).toHaveAttribute("href", "/insights/settings#retention");
    expect(screen.queryByTestId("kept-mine")).toBeNull();
    unmount();
    now({ "GET /insights/preferences": insightsPreferences({ enabled: false }) });
    const { container, client } = show(<KeptHowLong />);
    await waitFor(() => expect(client.isFetching()).toBe(0));
    expect(container).toBeEmptyDOMElement();
  });
});

describe("the limits of the server", () => {
  const GOES = "12 plays from before November 2025 would be summarized.";
  const raw = (count: number, changes: Partial<RetentionFound> = {}): RetentionFound => ({ ...rule("raw_plays", "Single plays", 400, { after: ["the list of single plays"] }), before: "2025-11-01", count, people: 1, text: count ? `${GOES} These things no longer work for that time: the list of single plays.` : "Nothing is from before November 2025.", ...changes }) as RetentionFound;
  const job = (changes: Partial<InsightsJob> = {}): InsightsJob => ({ id: "j1", kind: "cleanup", label: "Deleting what is no longer kept", status: "completed", origin: "user", step: null, waiting_for: null, percent: null, result: {}, has_result: false, error: null, cancel_requested: false, next_attempt_at: null, created_at: "2026-12-18T01:00:00Z", started_at: "2026-12-18T01:00:00Z", finished_at: "2026-12-18T01:00:05Z", ...changes });
  const routes = (changes: object = {}) => ({
    "GET /insights/preferences": insightsPreferences(),
    "GET /settings/insights": serverSettings(),
    "PUT /settings/insights": (call: Call) => call.body,
    "GET /insights/retention/preview": (call: Call): RetentionPreview => ({ items: [call.query.has("raw_plays") ? raw(12) : raw(0, { days: null, before: null, text: "Kept for good." })], last_run: null }),
    ...changes,
  });
  const group = () => screen.findByTestId("insights-server-group-retention");
  async function limitPlays(days: string) {
    const form = await group();
    await userEvent.click(within(form).getByRole("checkbox", { name: "Keep for good: Single plays" }));
    fireEvent.change(within(form).getByLabelText("Single plays"), { target: { value: days } });
  }

  beforeEach(() => void (permissions = ["library.stream", "system.manage"]));

  it("say what they would take before they're saved, and ask before anything goes with them", async () => {
    const { made } = serve(routes());
    show(<InsightsSettingsPage />);
    expect(await within(await group()).findByText("Nothing: there is nothing older than these limits.")).toBeInTheDocument(); // what is kept for good isn't in it
    await limitPlays("400");
    const effect = screen.getByTestId("limits-effect");
    expect(await within(effect).findByText(GOES, { exact: false })).toBeInTheDocument();
    expect(made("GET", "/insights/retention/preview").at(-1)!.query.get("raw_plays")).toBe("400");
    expect(within(effect).getByTestId("limits-apply")).toBeDisabled();
    expect(await violations()).toEqual([]);
    await userEvent.click(screen.getByTestId("insights-server-save"));
    const dialog = screen.getByRole("alertdialog", { name: "Save shorter limits?" });
    expect(dialog).toHaveTextContent("single plays that were summarized don’t come back");
    expect(dialog).toHaveTextContent(GOES);
    expect(made("PUT", "/settings/insights")).toHaveLength(0);
    await userEvent.click(within(dialog).getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(made("PUT", "/settings/insights")).toHaveLength(1));
    expect(made("PUT", "/settings/insights")[0].body).toMatchObject({ retention: { raw_plays: 400 } });
    await waitFor(() => expect(screen.getByRole("group", { name: "What goes next" })).toHaveFocus()); // “Save” is off again
  });

  it("are saved without a question when nothing goes, and not asked about outside their range", async () => {
    const { made } = serve(routes({ "GET /insights/retention/preview": { items: [raw(0)], last_run: null } }));
    show(<InsightsSettingsPage />);
    await limitPlays("10");
    expect(screen.getByTestId("limits-effect")).toHaveTextContent("This is counted once every limit is within its range.");
    await userEvent.click(screen.getByTestId("insights-server-save"));
    expect(made("PUT", "/settings/insights")).toHaveLength(0);
    fireEvent.change(screen.getByLabelText("Single plays"), { target: { value: "800" } });
    await waitFor(() => expect(made("GET", "/insights/retention/preview").at(-1)!.query.get("raw_plays")).toBe("800"));
    await waitFor(() => expect(screen.getByTestId("limits-effect").querySelector("[aria-busy='true']")).toBeNull());
    expect(made("GET", "/insights/retention/preview").some((c) => c.query.get("raw_plays") === "10")).toBe(false);
    await userEvent.click(screen.getByTestId("insights-server-save"));
    await waitFor(() => expect(made("PUT", "/settings/insights")).toHaveLength(1));
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("are applied on request, and say what that did", async () => {
    let status: InsightsJob["status"] = "running";
    const { made } = serve(
      routes({
        "GET /insights/retention/preview": { items: [raw(0)], last_run: job() },
        "POST /insights/retention/run": { job: job({ status: "queued", finished_at: null }) },
        "GET /insights/jobs/j1": () => job(status === "running" ? { status, percent: 40, finished_at: null } : { result: { raw_plays_count: 1204, sessions_count: 1 } }),
      }),
    );
    show(<InsightsSettingsPage />);
    const effect = await screen.findByTestId("limits-effect");
    expect(await within(effect).findByText(/Last applied .*: nothing was older than the limits\./)).toBeInTheDocument();
    await userEvent.click(within(effect).getByTestId("limits-apply"));
    expect(await within(effect).findByText("Being applied now: 40%")).toBeInTheDocument();
    expect(within(effect).getByTestId("limits-apply")).toBeDisabled();
    status = "completed";
    expect(await within(effect).findByText(/Last applied .*: 1,204 plays were summarized, 1 session of summarized plays went\./, undefined, { timeout: 4000 })).toBeInTheDocument();
    expect(made("POST", "/insights/retention/run")).toHaveLength(1);
  });

  it("are still asked about while Insights is off, where nobody can count", async () => {
    const { made } = serve(routes({ "GET /insights/preferences": insightsPreferences({ available: false }), "GET /settings/insights": { ...serverSettings(), enabled: false } }));
    show(<InsightsSettingsPage />);
    await limitPlays("400");
    expect(await group()).toHaveTextContent("While Insights is off, Sonara can’t say what a limit would take.");
    await userEvent.click(screen.getByTestId("insights-server-save"));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Sonara can’t say now how much that is.");
    expect(made("GET", "/insights/retention/preview")).toHaveLength(0);
  });
});

/**
 * The pages about the library, the server and one's devices, drawn from answers the server gave (`page-answers.json`: made-up
 * data, shortened rows): each page in every state, what can be opened and changed on it, and axe.
 */
import { createRequire } from "node:module";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { insightsStatus, insightsVocabulary, methodology } from "@/lib/insights/fixtures";
import RECORDED from "@/lib/insights/w3/page-answers.json";
import type { DatasetInfo } from "@/lib/insights/types";
import { AcquisitionInsights } from "../acquisition/acquisition-page";
import { AutomationInsights } from "../automation/automation-page";
import { BandwidthInsights } from "../bandwidth/bandwidth-page";
import { CostsInsights } from "../costs/costs-page";
import { DevicesInsights } from "../devices/devices-page";
import { LibraryCompleteness } from "../library/completeness-page";
import { LibraryContents } from "../library/contents-page";
import { LibraryTwins } from "../library/duplicates-page";
import { LibraryPlayed } from "../library/played-page";
import { MethodologyProvider } from "../methodology";
import { QualityInsights } from "../quality/quality-page";
import { ServerInsights } from "../server/server-page";
import { StorageInsights } from "../storage/storage-page";
import { CheckTracks } from "./check-page";
import { DetailsPage } from "./details-page";

const axe = createRequire(createRequire(import.meta.url).resolve("@axe-core/playwright"))("axe-core") as { run: (node: Element, options: object) => Promise<{ violations: { id: string; nodes: { html: string }[] }[] }> };

const ALL = ["library.stream", "library.view", "quality.use", "quality.manage", "storage.manage", "acquisition.manage", "acquisition.request", "flow.manage", "flow.use", "system.view", "system.manage", "metadata.edit", "subsonic.use"];
let permissions: string[] = ALL;
let pathname = "/insights/library";
let search = "";
const { insights, w3, router, devices, metadata, toast } = vi.hoisted(() => ({
  insights: { status: vi.fn(), vocabulary: vi.fn(), methodology: vi.fn(), query: vi.fn(), items: vi.fn() },
  w3: { library: vi.fn(), health: vi.fn(), items: vi.fn(), duplicates: vi.fn(), use: vi.fn(), useByAnybody: vi.fn(), check: vi.fn(), quality: vi.fn(), page: vi.fn(), charges: vi.fn(), optimization: vi.fn(), repair: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
  devices: { update: vi.fn() },
  metadata: { merge: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => pathname, useSearchParams: () => new URLSearchParams(search) }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions }, preferences: null }) }));
vi.mock("@/lib/auth/use-demo", () => ({ useGuestDemo: () => null }));
vi.mock("@/components/library/track-list", () => ({ TrackRow: ({ track }: { track: { title: string } }) => <div role="listitem">{track.title}</div> }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...insights } };
});
vi.mock("@/lib/insights/w3/api", async (original) => ({ ...(await original<typeof import("@/lib/insights/w3/api")>()), w3Api: w3 }));
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, devicesApi: { ...actual.devicesApi, ...devices }, metadataApi: { ...actual.metadataApi, ...metadata } };
});

type Answers = typeof RECORDED;
const copy = <K extends keyof Answers>(key: K): Answers[K] => structuredClone(RECORDED[key]);
/** A part of an answer in another state. */
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- the recorded answers' literal types don't allow other states
const loose = (value: unknown) => value as any;
const refusal = (status: number, code: string) => new ApiError({ status, code, message: "No.", details: {} });

const PAGES: Record<string, () => ReactNode> = {
  library: () => <LibraryContents />,
  completeness: () => <LibraryCompleteness />,
  played: () => <LibraryPlayed />,
  quality: () => <QualityInsights />,
  storage: () => <StorageInsights />,
  bandwidth: () => <BandwidthInsights />,
  costs: () => <CostsInsights />,
  acquisition: () => <AcquisitionInsights />,
  automation: () => <AutomationInsights />,
  server: () => <ServerInsights />,
  devices: () => <DevicesInsights />,
};

function show(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  const made = render(
    <QueryClientProvider client={client}>
      <MethodologyProvider>
        <h1>Insights</h1>
        {node}
      </MethodologyProvider>
    </QueryClientProvider>,
  );
  return { client, ...made };
}

/** The datasets these pages ask, with a sentence for each measure the recorded answers have. */
function vocabulary() {
  const metrics = (keys: string[]) => keys.map((key) => ({ key, label: key, unit: "count", additive: true, basis: "measured" as const, definition: null, description: `What ${key} means.` }));
  const dataset = (key: string, keys: string[], over: Partial<DatasetInfo> = {}): DatasetInfo => ({ key, label: key, description: "", scope: "administrative", listening: false, timeless: false, has_items: false, metrics: metrics(keys), dimensions: [], fields: [], ...over });
  return insightsVocabulary({
    datasets: [
      ...["storage", "traffic", "costs", "server", "files", "growth"].map((k) => dataset(k, [])),
      dataset("acquisition", ["success_rate", "completed", "failed", "average_time", "received_bytes", "retries"]),
      dataset("flow", ["success_rate"], { dimensions: [{ key: "trigger", label: "Started by", kind: "choice", entity: null, grain: null, overlaps: false, basis: "measured", description: "", values: [{ id: "schedule", label: "On schedule" }] }] }),
      dataset("devices", ["plays"], { dimensions: [{ key: "type", label: "Kind", kind: "choice", entity: null, grain: null, overlaps: false, basis: "measured", description: "", values: [{ id: "mobile", label: "Phone" }] }] }),
      dataset("library", ["tracks"], { timeless: true, has_items: true }),
    ],
  });
}

beforeEach(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.scrollIntoView ??= () => {};
  permissions = ALL;
  pathname = "/insights/library";
  search = "";
  for (const fn of [...Object.values(insights), ...Object.values(w3), ...Object.values(router), ...Object.values(devices), ...Object.values(metadata), ...Object.values(toast)]) fn.mockReset();
  insights.status.mockResolvedValue(insightsStatus());
  insights.vocabulary.mockResolvedValue(vocabulary());
  insights.methodology.mockResolvedValue(methodology());
  w3.library.mockResolvedValue(copy("/library"));
  w3.health.mockResolvedValue(copy("/library/health"));
  w3.use.mockResolvedValue(copy("/library/utilization"));
  w3.useByAnybody.mockResolvedValue(copy("/library/utilization/server"));
  w3.quality.mockResolvedValue(copy("/quality"));
  w3.optimization.mockResolvedValue(copy("/optimization"));
  w3.items.mockResolvedValue(copy("/library/items?check=genre"));
  w3.duplicates.mockResolvedValue(copy("/library/duplicates?kind=artists"));
  w3.charges.mockResolvedValue({ items: [] });
  w3.page.mockImplementation(async (page: string) => copy(`/${page}` as keyof Answers));
  insights.query.mockImplementation(async () => copy("/acquisition").downloads.data!.total);
});

describe("every page", () => {
  it.each(Object.keys(PAGES))("%s: draws what the server answers, with nothing axe objects to", async (name) => {
    const { container } = show(PAGES[name]());
    await waitFor(() => expect(container.querySelector("[data-chart], dl, table")).not.toBeNull());
    expect(screen.queryByRole("alert")).toBeNull();
    expect(container.textContent).not.toMatch(/undefined|NaN|\[object/);
    const found = await axe.run(container, { runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"], rules: { "color-contrast": { enabled: false }, "target-size": { enabled: false }, region: { enabled: false }, "landmark-one-main": { enabled: false } } });
    expect(found.violations.map((v) => `${v.id}: ${v.nodes[0].html.slice(0, 200)}`)).toEqual([]);
  });

  it.each(["library", "completeness", "played", "quality", "storage", "bandwidth", "costs", "acquisition", "automation", "server", "devices"])("%s: says that it couldn't load, and tries again", async (name) => {
    for (const fn of [w3.library, w3.health, w3.use, w3.quality, w3.page]) fn.mockRejectedValue(refusal(500, "internal_error"));
    w3.useByAnybody.mockRejectedValue(refusal(500, "internal_error"));
    const { container } = show(PAGES[name]());
    const alert = (await screen.findAllByRole("alert"))[0];
    expect(alert).toHaveTextContent(/Couldn’t load/);
    w3.library.mockResolvedValue(copy("/library"));
    w3.health.mockResolvedValue(copy("/library/health"));
    w3.use.mockResolvedValue(copy("/library/utilization"));
    w3.quality.mockResolvedValue(copy("/quality"));
    w3.page.mockImplementation(async (page: string) => copy(`/${page}` as keyof Answers));
    await userEvent.click(within(alert).getByRole("button", { name: /try again|retry/i }));
    await waitFor(() => expect(container.querySelector("[data-chart], dl, table")).not.toBeNull());
  });

  it.each(["storage", "bandwidth", "costs", "acquisition", "automation", "server", "devices"] as const)("%s: a part that fails takes none of the others with it", async (name) => {
    const answer = loose(copy(`/${name}`));
    const parts = Object.keys(answer).filter((k) => answer[k]?.status !== undefined && k !== "limits");
    const first = parts[0];
    answer[first] = { status: "unavailable", message: "The disk didn’t answer.", as_of: null, data: null };
    w3.page.mockResolvedValue(answer);
    const { container } = show(PAGES[name]());
    expect(await screen.findByText(/The disk didn’t answer\./)).toBeInTheDocument();
    expect(container.querySelectorAll("[data-chart], dl, table").length).toBeGreaterThan(0);
  });

  it.each(["bandwidth", "acquisition", "automation", "devices"] as const)("%s: says once that there is nothing, instead of one empty part after another", async (name) => {
    const answer = loose(copy(`/${name}`));
    for (const k of Object.keys(answer)) if (answer[k]?.status !== undefined) answer[k] = { status: "empty", message: "Nothing was recorded in this period.", as_of: null, data: null };
    w3.page.mockResolvedValue(answer);
    show(PAGES[name]());
    expect(await screen.findByText(/^(Nothing|No) .*(yet|period)/)).toBeInTheDocument();
    expect(screen.queryByText("Nothing was recorded in this period.")).toBeNull();
  });
});

describe("the period", () => {
  it("is asked for as the address says, and links keep it", async () => {
    search = "period=year:2025&compare=year_before";
    pathname = "/insights/acquisition";
    show(<AcquisitionInsights />);
    await screen.findByTestId("acquisition-numbers");
    expect(w3.page).toHaveBeenCalledWith("acquisition", expect.objectContaining({ spec: "year:2025" }), "year_before");
    const details = within(screen.getByTestId("number-completed")).getByRole("link");
    expect(details).toHaveAttribute("href", expect.stringContaining("/insights/acquisition/details?"));
    expect(new URL(details.getAttribute("href")!, "http://x").searchParams.get("period")).toBe("year:2025");
  });
});

describe("acquisition", () => {
  it("says why downloads failed and what helps, and leads to them", async () => {
    show(<AcquisitionInsights />);
    const part = await screen.findByTestId("acquisition-failures");
    const reason = within(part).getByTestId("reason-invalid");
    expect(reason).toHaveTextContent("Not a usable file");
    expect(reason).toHaveTextContent("Another source may have a better one.");
    expect(within(reason).getByRole("link", { name: "2 downloads: Not a usable file" })).toHaveAttribute("href", expect.stringContaining("failure"));
    expect(within(part).getByRole("link", { name: "Failed downloads" })).toHaveAttribute("href", "/downloads?filter=failed");
  });

  it("explains a rate that no term explains with the measure's own sentence", async () => {
    show(<AcquisitionInsights />);
    await userEvent.click(await screen.findByRole("button", { name: "What “Success rate” means" }));
    expect(await screen.findByText("What success_rate means.")).toBeInTheDocument();
  });

  it("leaves out what nobody looked at, and doesn't make a share of a few", async () => {
    const answer = loose(copy("/acquisition"));
    expect(answer.upgrades.status).toBe("empty");
    answer.matching = { status: "ok", message: null, as_of: null, data: { reviewed: 12, suggestion_taken: 9, other_track_chosen: 2, refused: 1, accuracy: null, needed: 20 } };
    w3.page.mockResolvedValue(answer);
    show(<AcquisitionInsights />);
    expect(await screen.findByText("Too few to tell")).toBeInTheDocument();
    expect(screen.getByText("A share takes 20 reviewed entries; there are 12.")).toBeInTheDocument();
    expect(screen.queryByTestId("acquisition-upgrades")).toBeNull();
  });

  it("says what is waiting now", async () => {
    const answer = loose(copy("/acquisition"));
    answer.pending.data = { queued: 4, running: 1, awaiting_approval: 3, paused: 0, waiting_to_retry: 2 };
    w3.page.mockResolvedValue(answer);
    show(<AcquisitionInsights />);
    expect(await screen.findByTestId("acquisition-pending")).toHaveTextContent("Right now: 1 download running, 4 waiting (2 of them to be tried again), and 3 downloads waiting for approval.");
  });
});

describe("automation", () => {
  it("leads to each of the last runs", async () => {
    const answer = copy("/automation");
    show(<AutomationInsights />);
    const part = await screen.findByTestId("automation-recent");
    const run = answer.recent.data![0];
    const link = within(part).getByTestId(`run-${run.id}`);
    expect(link).toHaveAttribute("href", `/flow/runs/${run.id}`);
    await waitFor(() => expect(link).toHaveTextContent("On schedule"));
    expect(part).not.toHaveTextContent("schedule ·  ·");
  });

  it("counts what was triggered but didn't run apart", async () => {
    show(<AutomationInsights />);
    expect(await screen.findByTestId("automation-numbers")).toHaveTextContent("Once, a workflow was triggered but didn’t run");
  });

  it("says since when runs are recorded", async () => {
    show(<AutomationInsights />);
    expect((await screen.findAllByText("Recorded since Dec 17, 2026, so 2 of 30 days count."))[0]).toBeInTheDocument();
  });
});

describe("the server", () => {
  it("says in one line that everything runs, or what doesn't and what that means", async () => {
    const answer = loose(copy("/server"));
    for (const p of answer.health.data) p.status = "ok";
    w3.page.mockResolvedValue(answer);
    show(<ServerInsights />);
    expect(await screen.findByTestId("server-health")).toHaveTextContent("Database, Redis, Workers, and Scheduler are running.");
    cleanup();
    answer.health.data[2].status = "down";
    show(<ServerInsights />);
    expect(await screen.findByTestId("server-health")).toHaveTextContent("Without them, scans, conversions and downloads wait");
    expect(screen.getByTestId("server-health")).not.toHaveTextContent("Database");
  });

  it("offers a cache's limit only to people who may change it", async () => {
    permissions = ["library.stream", "system.view"];
    show(<ServerInsights />);
    expect(await screen.findByTestId("server-caches")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Change the limit/ })).toBeNull();
  });

  it("tells how pictures of the Visualizer did, or why there is nothing to tell", async () => {
    show(<ServerInsights />);
    const numbers = await screen.findByTestId("visualizer-numbers");
    for (const [label, value] of [["Opened", "40"], ["Problems per 100", "10"], ["Couldn’t be drawn", "1"], ["Too slow", "2"]]) {
      expect(numbers).toHaveTextContent(label);
      expect(numbers).toHaveTextContent(value);
    }
    expect(screen.getByTestId("server-visualizer-by")).toHaveTextContent("Sonara Desktop");
    cleanup();
    const answer = loose(copy("/server"));
    answer.visualizer = { status: "empty", message: "The Visualizer is off on this server.", as_of: null, data: null };
    w3.page.mockResolvedValue(answer);
    show(<ServerInsights />);
    expect(await screen.findByTestId("server-visualizer")).toHaveTextContent("The Visualizer is off on this server.");
    expect(screen.queryByTestId("server-visualizer-by")).toBeNull();
  });
});

describe("devices", () => {
  it("renames and groups a device, and then asks again", async () => {
    const user = userEvent.setup();
    const item = copy("/devices").devices.data!.items[0];
    devices.update.mockResolvedValue({ id: item.device_id, name: "Kitchen", group_name: "Home" });
    show(<DevicesInsights />);
    const edit = await screen.findByRole("button", { name: `Edit ${item.name}` });
    await user.click(edit);
    const dialog = await screen.findByRole("dialog");
    const name = within(dialog).getByRole("textbox", { name: "Name" });
    expect(name).toHaveFocus();
    expect(name).toHaveValue(item.name);
    await user.clear(name);
    await user.type(name, "Kitchen");
    const asked = w3.page.mock.calls.length;
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(devices.update).toHaveBeenCalledWith(item.device_id, { name: "Kitchen", group_name: item.group }));
    await waitFor(() => expect(w3.page.mock.calls.length).toBeGreaterThan(asked));
    await waitFor(() => expect(screen.getByRole("button", { name: `Edit ${item.name}` })).toHaveFocus());
  });

  it("offers no changes for apps that are only known by a name, and says when a time isn't known", async () => {
    const answer = loose(copy("/devices"));
    const items = answer.devices.data.items;
    const app = items.find((i: { device_id: string | null }) => i.device_id === null);
    app.listened_ms = 0;
    app.plays = 2;
    w3.page.mockResolvedValue(answer);
    show(<DevicesInsights />);
    await screen.findByTestId("devices-list");
    const line = screen.getAllByTestId("device-use").find((r) => r.dataset.deviceKey === app.key)!;
    expect(line).toHaveTextContent("Time not known");
    expect(within(line).queryByRole("button")).toBeNull();
  });
});

describe("costs", () => {
  it("shows what a module reports beside the estimates, with its name", async () => {
    const accounts = copy("/costs").accounts.data!;
    w3.charges.mockResolvedValue({ items: [{ module_id: "m", module_name: "Bill reader", key: "k", label: "November", provider: accounts[0].id, from: "2026-11-01", to: "2026-11-30", amount: 7.31, currency: "USD", final: true, computed_at: "2026-12-01T00:00:00Z" }] });
    show(<CostsInsights />);
    expect(await screen.findByText(/Bill reader/)).toBeInTheDocument();
    expect(screen.getByText(/7\.31/)).toBeInTheDocument();
  });
});

describe("a list of tracks", () => {
  it("starts a repair for the tracks of the list", async () => {
    search = "check=genre";
    const answer = loose(copy("/library/items?check=genre"));
    const repair = { key: "enrich", label: "Look the tracks up", sentence: "Asks the services that are on.", kind: "tracks", path: "/metadata/jobs", body: { what: "genre" }, max_tracks: 100, available: true };
    answer.repairs = [repair, { ...repair, key: "off", label: "Ask another service", available: false }];
    answer.next_offset = null;
    answer.total = answer.items.length;
    w3.items.mockResolvedValue(answer);
    w3.repair.mockResolvedValue({});
    show(<CheckTracks home="library" />);
    expect(await screen.findByRole("heading", { level: 2, name: answer.check.label })).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Start: Look the tracks up" }));
    await waitFor(() => expect(w3.repair).toHaveBeenCalledWith(expect.objectContaining({ key: "enrich" }), answer.items.map((i: { track: { id: string } }) => i.track.id)));
    expect(toast.success).toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Start: Ask another service" })).toBeNull();
    expect(screen.getByTestId("repair-off")).toHaveTextContent("An administrator can change that.");
  });

  it("says so when the address names no check", () => {
    show(<CheckTracks home="quality" />);
    expect(screen.getByText(/This address names no check/)).toBeInTheDocument();
    expect(w3.items).not.toHaveBeenCalled();
  });
});

describe("entries that may be one", () => {
  const twin = (id: string, name: string) => ({ id, name, detail: null, musicbrainz_id: null, artwork_url: null, year: null, tracks: 3, albums: 1 });

  it("compares the first with the others in the merge dialog", async () => {
    w3.duplicates.mockResolvedValue({ kind: "artists", groups: [{ reason: "spelling", reason_label: "Nearly the same name", different_ids: true, entries: [twin("a", "Björk"), twin("b", "Bjork")] }], total: 1, next_offset: null });
    show(<LibraryTwins />);
    const group = await screen.findByTestId("twin-group");
    expect(group).toHaveTextContent("MusicBrainz lists them as different");
    await userEvent.click(within(group).getByRole("button", { name: "Compare and merge: Björk, Bjork" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("Bjork");
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(metadata.merge).not.toHaveBeenCalled();
    await waitFor(() => expect(within(group).getByRole("button", { name: /Compare and merge/ })).toHaveFocus());
  });

  it("isn't there for people who may not edit metadata", () => {
    permissions = ["library.stream"];
    show(<LibraryTwins />);
    expect(w3.duplicates).not.toHaveBeenCalled();
    expect(screen.queryByTestId("twin-group")).toBeNull();
  });
});

describe("what is behind a number", () => {
  it("asks for the same measures of just that, split by something else", async () => {
    pathname = "/insights/acquisition/details";
    const filter = { field: "failure", op: "eq", value: "invalid" };
    search = `of=downloads&filter=${encodeURIComponent(JSON.stringify(filter))}`;
    // The dataset has to know the field, otherwise the filter is left out
    const words = vocabulary();
    words.datasets.find((d) => d.key === "acquisition")!.fields = [{ key: "failure", label: "Reason", kind: "choice", entity: null, grain: null, ops: ["eq"], unit: null, minimum: null, maximum: null, group: "", values: [{ id: "invalid", label: "Not a usable file" }] }];
    insights.vocabulary.mockResolvedValue(words);
    show(<DetailsPage home="acquisition" />);
    expect(await screen.findByTestId("details-totals")).toBeInTheDocument();
    const asked = insights.query.mock.calls.map(([q]) => q as { metrics: string[]; filters: unknown; dimensions?: string[] });
    expect(asked[0]).toMatchObject({ dataset: "acquisition", metrics: ["failed", "retries"], filters: filter });
    await waitFor(() => expect(insights.query.mock.calls.some(([q]) => (q as { dimensions?: string[] }).dimensions?.[0] === "provider")).toBe(true));
    expect(screen.getByRole("link", { name: /Acquisition/ })).toHaveAttribute("href", "/insights/acquisition");
  });

  it("names the page when an address means nothing here", () => {
    search = "of=traffic";
    show(<DetailsPage home="library" />);
    expect(screen.getByText(/This address names no numbers/)).toBeInTheDocument();
    expect(insights.query).not.toHaveBeenCalled();
  });
});

describe("out of date", () => {
  it("keeps the numbers from before when newer ones can't be had", async () => {
    const { client } = show(<ServerInsights />);
    await screen.findByTestId("server-numbers");
    w3.page.mockRejectedValue(refusal(503, "unavailable"));
    await act(() => client.refetchQueries());
    expect(await screen.findByTestId("insights-out-of-date")).toHaveTextContent(/Out of date: from/);
    expect(screen.getByTestId("server-numbers")).toBeInTheDocument();
  });
});

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { dimensionColumn, insightsResult, insightsStatus, insightsVocabulary, metricColumn } from "@/lib/insights/fixtures";
import { exportFile, SONGS } from "@/lib/insights/w4/fixtures";
import { expectAccessible, refusal, renderWithQueries } from "@/lib/insights/w4/testing";
import { BehindSheet, itemValues } from "./behind/behind-sheet";
import { ExportDialog } from "./export-dialog";
import { ImportDialog } from "./import-dialog";

const { api, exportsApi, tracks, play } = vi.hoisted(() => ({
  api: { status: vi.fn(), vocabulary: vi.fn(), items: vi.fn(), query: vi.fn(), filters: vi.fn() },
  exportsApi: { create: vi.fn(), get: vi.fn(), formats: vi.fn() },
  tracks: { byIds: vi.fn() },
  play: vi.fn(),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/insights", useSearchParams: () => new URLSearchParams() }));
vi.mock("@/lib/library/play", () => ({ playTracks: play }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] } }) }));
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, tracksApi: { ...actual.tracksApi, ...tracks } };
});
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/insights/w4/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/w4/api")>();
  return { ...actual, exportsApi: { ...actual.exportsApi, ...exportsApi } };
});

const QUERY = { dataset: "songs", metrics: ["tracks"], dimensions: ["artist"], period: { preset: "last_30" as const } };
beforeEach(() => {
  vi.clearAllMocks();
  api.status.mockResolvedValue(insightsStatus());
  api.vocabulary.mockResolvedValue(insightsVocabulary({ datasets: [SONGS] }));
  api.filters.mockResolvedValue({ items: [] });
  exportsApi.formats.mockResolvedValue({ items: [] });
});

describe("Saving as a file", () => {
  const result = insightsResult({ columns: [dimensionColumn("artist", "Artist"), metricColumn("tracks", "Tracks")] });
  it("says what is in it and gives it when it's there", async () => {
    exportsApi.create.mockResolvedValue(exportFile());
    renderWithQueries(<ExportDialog ask={{ kind: "query", query: QUERY }} result={result} chart={{ type: "bar" }} name="Top artists" onClose={vi.fn()} />);
    expect(screen.getByTestId("export-contents")).toHaveTextContent("0 rows with artist, tracks. Days: Last 30 days. What isn’t known stays empty.");
    await expectAccessible(screen.getByRole("dialog"));
    await userEvent.click(screen.getByRole("radio", { name: "Picture (PNG)" }));
    await userEvent.click(screen.getByTestId("export-make"));
    expect(await screen.findByTestId("export-download")).toHaveAttribute("href", "/api/v1/insights/exports/f1/file");
    expect(exportsApi.create).toHaveBeenCalledWith({ kind: "query", query: QUERY, format: "png", title: "Top artists", names: false, chart: { type: "bar", dark: false } });
  });
  it("follows one that takes longer, and says when it couldn't be made", async () => {
    exportsApi.create.mockResolvedValue(exportFile({ status: "running", percent: 40 }));
    exportsApi.get.mockResolvedValue(exportFile({ status: "failed", error: { code: "too_large", message: "It would be larger than this server allows." } }));
    renderWithQueries(<ExportDialog ask={{ kind: "history", period: { preset: "lifetime" } }} name="History" onClose={vi.fn()} />);
    await userEvent.click(screen.getByTestId("export-make"));
    expect(await screen.findByTestId("export-state")).toHaveTextContent("You can close this");
    expect(await screen.findByRole("alert", {}, { timeout: 4000 })).toHaveTextContent("larger than this server allows");
  });
  it("leaves other people's names out unless somebody asks for them", async () => {
    exportsApi.create.mockResolvedValue(exportFile());
    renderWithQueries(<ExportDialog ask={{ kind: "query", query: QUERY }} result={insightsResult({ columns: [dimensionColumn("person", "Person", { entity: "account" })] })} name="People" onClose={vi.fn()} />);
    expect(screen.queryByRole("radio", { name: "Picture (PNG)" })).toBeNull(); // not drawn, so no picture
    const names = screen.getByRole("switch", { name: /Names of other people/ });
    expect(names).not.toBeChecked();
    await userEvent.click(names);
    await userEvent.click(screen.getByTestId("export-make"));
    await waitFor(() => expect(exportsApi.create).toHaveBeenCalledWith(expect.objectContaining({ names: true })));
  });
  it("offers no module's format for an answer about other people", async () => {
    exportsApi.formats.mockResolvedValue({ items: [{ module_id: "org.example.sheets", module_name: "Sheets", key: "ods", label: "Spreadsheet", description: null, file: null, media_type: null, allowed: true }] });
    const about = (entity: string) => insightsResult({ columns: [dimensionColumn("who", "Who", { entity })] });
    const { unmount } = renderWithQueries(<ExportDialog ask={{ kind: "query", query: QUERY }} result={about("listener_device")} name="Devices" onClose={vi.fn()} />);
    expect(await screen.findByRole("radio", { name: "Spreadsheet" })).toBeDisabled();
    expect(screen.getByText(/so a module doesn’t get it/)).toBeInTheDocument();
    unmount();
    renderWithQueries(<ExportDialog ask={{ kind: "query", query: QUERY }} result={about("artist")} name="Artists" onClose={vi.fn()} />);
    expect(await screen.findByRole("radio", { name: "Spreadsheet" })).toBeEnabled();
  });
  it("says why not, and stays", async () => {
    exportsApi.create.mockRejectedValue(refusal(409, "conflict", { limit: 3 }, "Three files are being made already."));
    renderWithQueries(<ExportDialog ask={{ kind: "history" }} name="History" onClose={vi.fn()} />);
    await userEvent.click(screen.getByTestId("export-make"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Three files are being made already.");
  });
});

describe("Importing", () => {
  const file = (contents: string) => new File([contents], "d.json", { type: "application/json" });
  it("says what can't be matched before anything is made", async () => {
    const review = { name: "Evenings", widgets: 2, unmatched: [{ widget: "a", title: "Top", field: "artist", kind: "artist", name: "Nobody", reason: "missing" as const }], problems: [] };
    const send = vi.fn(async () => review);
    const made = vi.fn();
    renderWithQueries(<ImportDialog what="dashboard" send={send} onMade={made} onClose={vi.fn()} />);
    await userEvent.upload(screen.getByTestId("insights-import-file"), file('{"format":1}'));
    expect(await screen.findByTestId("import-unmatched")).toHaveTextContent("“Nobody” isn’t in this library (in Top)");
    expect(send).toHaveBeenCalledWith({ file: { format: 1 }, preview: true });
    await expectAccessible(screen.getByRole("dialog"));
    await userEvent.click(screen.getByTestId("insights-import-make"));
    await waitFor(() => expect(made).toHaveBeenCalled());
    expect(send).toHaveBeenLastCalledWith({ file: { format: 1 }, name: "Evenings" });
  });
  it("refuses what isn't a file of Insights", async () => {
    const send = vi.fn();
    renderWithQueries(<ImportDialog what="report" send={send} onMade={vi.fn()} onClose={vi.fn()} />);
    await userEvent.upload(screen.getByTestId("insights-import-file"), file("[1, 2"));
    expect(await screen.findByRole("alert")).toHaveTextContent("This isn’t a file saved by Sonara Insights.");
    expect(send).not.toHaveBeenCalled();
    send.mockRejectedValue(refusal(422, "validation_error", { fields: { file: ["is a dashboard, not a report"] } }));
    await userEvent.upload(screen.getByTestId("insights-import-file"), file('{"format":1}'));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("This file is a dashboard, not a report."));
  });
});

describe("What is behind a number", () => {
  const item = (key: string, over = {}) => ({ key, title: `Song ${key}`, artist: "Somebody", image: null, track_id: `t${key}`, values: { tracks: 1 }, ...over });
  it("lists the recordings page by page, and plays them", async () => {
    api.items.mockImplementation(async ({ offset }: { offset: number }) => ({ items: offset ? [item("51")] : [item("1"), item("2", { track_id: null })], total: 51, hidden: 2, next_offset: offset ? null : 50 }));
    tracks.byIds.mockResolvedValue({ items: [{ id: "t1" }] });
    renderWithQueries(<BehindSheet behind={{ title: "FLAC", question: QUERY, drill: { field: "codec", op: "eq", value: "flac" }, from: "By format" }} onClose={vi.fn()} />);
    const list = await screen.findByTestId("behind-recordings");
    expect(within(list).getByText(/Not in your library/)).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("1 to 2 of 51 recordings (2 more can’t be shown to your account)");
    expect(api.items.mock.calls[0][0]).toMatchObject({ dataset: "songs", filters: { field: "codec", op: "eq", value: "flac" }, offset: 0 });
    await userEvent.click(screen.getByRole("button", { name: "Play" }));
    await waitFor(() => expect(play).toHaveBeenCalledWith([{ id: "t1" }], 0, { source: { kind: "insights" } }));
    await userEvent.click(screen.getByRole("button", { name: /Next/ }));
    expect(await screen.findByText("Song 51")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveFocus();
    await expectAccessible(screen.getByRole("dialog"));
  });
  it("says that older plays were summarized, beside what is listed and instead of “nothing matches”", async () => {
    api.items.mockResolvedValue({ items: [item("1")], total: 1, hidden: 0, summarized: true, next_offset: null });
    const { unmount } = renderWithQueries(<BehindSheet behind={{ title: "FLAC", question: QUERY, drill: null }} onClose={vi.fn()} />);
    expect(await screen.findByText("Older plays were summarized, so what was played then isn’t in this list.")).toBeInTheDocument();
    unmount();
    api.items.mockResolvedValue({ items: [], total: 0, hidden: 0, summarized: true, next_offset: null });
    renderWithQueries(<BehindSheet behind={{ title: "FLAC", question: QUERY, drill: null }} onClose={vi.fn()} />);
    expect(await screen.findByText("The plays of these days were summarized, and this isn’t known for them any more.")).toBeInTheDocument();
  });
  it("says beside a recording what there is, one or many", () => {
    const metric = (key: string, label: string, unit = "count") => ({ ...SONGS.metrics[0], key, label, unit });
    const metrics = [metric("plays", "Plays"), metric("listened_ms", "Listening time", "ms"), metric("completed", "Completed plays"), metric("skips", "Skips"), metric("starts", "Starts")];
    expect(itemValues({ values: { plays: 1, listened_ms: 240_000, completed: 1, skips: 0, starts: 1 } }, metrics)).toBe("1 play, 4 min, 1 completed play");
    expect(itemValues({ values: { plays: 2, listened_ms: 240_000, completed: 2, skips: 1, starts: 3 } }, metrics)).toBe("2 plays, 4 min, 2 completed plays, 1 skip, 3 starts");
  });
  it("splits another way what has no recordings", async () => {
    api.vocabulary.mockResolvedValue(insightsVocabulary({ datasets: [{ ...SONGS, has_items: false }] }));
    api.query.mockResolvedValue(insightsResult({ columns: [dimensionColumn("codec", "Codec"), metricColumn("tracks", "Tracks")] }));
    renderWithQueries(<BehindSheet behind={{ title: "Somebody", question: QUERY, drill: null }} onClose={vi.fn()} />);
    await waitFor(() => expect(api.query).toHaveBeenCalled());
    expect(api.query.mock.calls[0][0]).toMatchObject({ dimensions: ["codec"], metrics: ["tracks"], other: true });
    expect(screen.getByRole("combobox", { name: "Split by" })).toHaveTextContent("Codec");
  });
});

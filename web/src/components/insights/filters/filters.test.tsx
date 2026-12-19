import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { insightsResult, insightsStatus, row } from "@/lib/insights/fixtures";
import type { FilterNode, InsightsQuery, SavedFilter } from "@/lib/insights/types";
import { SONGS } from "@/lib/insights/w4/fixtures";
import { expectAccessible, refusal, renderWithQueries } from "@/lib/insights/w4/testing";
import { FilterDialog } from "./filter-dialog";

const { api, search } = vi.hoisted(() => ({
  api: { status: vi.fn(), query: vi.fn(), filters: vi.fn(), createFilter: vi.fn(), updateFilter: vi.fn(), removeFilter: vi.fn() },
  search: { search: vi.fn() },
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, searchApi: { ...actual.searchApi, ...search } };
});

const saved = (over: Partial<SavedFilter> = {}): SavedFilter => ({
  id: "f1",
  name: "Old vinyl rips",
  dataset: "songs",
  filters: { field: "artist", op: "eq", value: "a-9" },
  available: true,
  missing: [],
  labels: { "a-9": "Hania Rani" },
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  ...over,
});

const apply = vi.fn();
const close = vi.fn();
const open = (value: FilterNode | null = null) => renderWithQueries(<FilterDialog dataset={SONGS} value={value} onApply={apply} onClose={close} />);
const choose = async (box: HTMLElement, option: string) => {
  await userEvent.click(box);
  await userEvent.click(await screen.findByRole("option", { name: option }));
};

beforeEach(() => {
  vi.clearAllMocks();
  apply.mockReturnValue(undefined);
  api.status.mockResolvedValue(insightsStatus());
  api.filters.mockResolvedValue({ items: [] });
  api.query.mockImplementation(async (q: InsightsQuery) =>
    q.dimensions?.length
      ? insightsResult({ total_rows: 2, rows: [row({ codec: ["flac", "FLAC"], artist: ["a-1", "Björk"] }, { tracks: 9 }), row({ codec: ["mp3", "MP3"], artist: ["a-2", "Can"] }, { tracks: 4 })] })
      : insightsResult({ labels: { "a-1": "Björk" } }),
  );
});

describe("the filter dialog", () => {
  it("is one line for one condition, and says what it means", async () => {
    open();
    expect(screen.getByTestId("filter-sentence")).toHaveTextContent("Nothing is filtered");
    await userEvent.click(screen.getByRole("button", { name: "Filter by something" }));
    // The new line has the focus, and nothing asks yet how lines belong together.
    expect(screen.getByRole("combobox", { name: "What" })).toHaveFocus();
    expect(screen.queryByRole("combobox", { name: "How these belong together" })).toBeNull();
    await choose(screen.getByRole("combobox", { name: "What" }), "Release year");
    await userEvent.type(screen.getByRole("textbox", { name: "Release year" }), "1990");
    expect(screen.getByTestId("filter-sentence")).toHaveTextContent("Only what matches counts: Release year is at least 1990.");
    await expectAccessible(screen.getByRole("dialog"));
    await userEvent.click(screen.getByTestId("filter-apply"));
    expect(apply).toHaveBeenCalledWith({ field: "year", op: "gte", value: 1990 });
    expect(close).toHaveBeenCalled();
  });

  it("finds a field by its name where there are many", async () => {
    const more = Array.from({ length: 20 }, (_, i) => ({ ...SONGS.fields[0], key: `f${i}`, label: `Field ${i}` }));
    renderWithQueries(<FilterDialog dataset={{ ...SONGS, fields: [...SONGS.fields, ...more] }} value={null} onApply={apply} onClose={close} />);
    await userEvent.click(screen.getByTestId("filter-add"));
    const what = screen.getByRole("button", { name: "What: Artist" });
    expect(what).toHaveFocus();
    await userEvent.click(what);
    await userEvent.type(screen.getByRole("textbox", { name: "Search: What" }), "release");
    expect(screen.getAllByRole("option")).toHaveLength(1);
    await userEvent.click(screen.getByRole("option", { name: "Release year" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Release year" }), "1990");
    await userEvent.click(screen.getByTestId("filter-apply"));
    expect(apply).toHaveBeenCalledWith({ field: "year", op: "gte", value: 1990 });
  });

  it("lists many fields under their headings, each heading once", async () => {
    const [field] = SONGS.fields;
    const many = Array.from({ length: 18 }, (_, i) => ({ ...field, key: `f${i}`, label: `Field ${i}`, group: i % 2 ? "Credits" : "When" }));
    renderWithQueries(<FilterDialog dataset={{ ...SONGS, fields: many }} value={null} onApply={apply} onClose={close} />);
    await userEvent.click(screen.getByTestId("filter-add"));
    await userEvent.click(screen.getByRole("button", { name: "What: Field 0" }));
    expect(screen.getAllByText("When")).toHaveLength(1);
    expect(screen.getAllByText("Credits")).toHaveLength(1);
    expect(screen.getAllByRole("option").map((o) => o.textContent).slice(0, 10)).toEqual([0, 2, 4, 6, 8, 10, 12, 14, 16, 1].map((n) => `Field ${n}`));
  });

  it("says what is missing at the condition, and stays", async () => {
    open();
    await userEvent.click(screen.getByTestId("filter-add"));
    expect(screen.queryByRole("alert")).toBeNull(); // not before it was tried
    await userEvent.click(screen.getByTestId("filter-apply"));
    expect(within(screen.getByTestId("filter-condition")).getByRole("alert")).toHaveTextContent("Choose at least one.");
    expect(apply).not.toHaveBeenCalled();
  });

  it("takes values from the data, with the arrow keys", async () => {
    open({ field: "codec", op: "in", value: ["opus"] });
    const picker = screen.getByTestId("filter-values");
    expect(picker).toHaveAccessibleName("Codec: opus. Choose more");
    await userEvent.click(picker);
    await screen.findByRole("option", { name: "MP3" });
    expect(api.query).toHaveBeenCalledWith(expect.objectContaining({ dataset: "songs", metrics: ["tracks"], dimensions: ["codec"], period: { preset: "lifetime" } }));
    await userEvent.keyboard("{ArrowDown}{Enter}");
    expect(screen.getByRole("option", { name: "MP3" })).toHaveAttribute("aria-selected", "true");
    await userEvent.keyboard("{Escape}");
    await userEvent.click(screen.getByRole("button", { name: "Leave out opus" }));
    expect(document.body).not.toHaveFocus(); // the button that was used is gone
    expect(screen.getByTestId("filter-sentence")).toHaveTextContent("Codec is MP3.");
    await userEvent.click(screen.getByTestId("filter-apply"));
    expect(apply).toHaveBeenCalledWith({ field: "codec", op: "eq", value: "mp3" });
  });

  it("asks the next measure when the first one isn't known by a field", async () => {
    api.query.mockRejectedValueOnce(refusal(422, "validation_error", { fields: { dimensions: ["“Tracks” isn't known by “Codec”"] } }));
    open({ field: "codec", op: "in", value: ["opus"] });
    await userEvent.click(screen.getByTestId("filter-values"));
    expect(await screen.findByRole("option", { name: "FLAC" })).toBeInTheDocument();
    expect(api.query.mock.calls.map(([q]) => q.metrics[0])).toEqual(["tracks", "duration_ms"]);
  });

  it("searches artists in the library and keeps their names", async () => {
    search.search.mockResolvedValue({ artists: [{ id: "a-7", name: "Sigur Rós", track_count: 3 }], albums: [], tracks: [] });
    open();
    await userEvent.click(screen.getByTestId("filter-add"));
    await userEvent.click(screen.getByTestId("filter-values"));
    await userEvent.type(await screen.findByRole("combobox", { name: "Search artist" }), "sigur");
    await userEvent.click(await screen.findByRole("option", { name: "Sigur Rós" }));
    await userEvent.keyboard("{Escape}");
    expect(screen.getByTestId("filter-sentence")).toHaveTextContent("Artist is Sigur Rós.");
  });

  it("looks up names it doesn't have instead of calling them gone", async () => {
    let answer: (value: unknown) => void = () => undefined;
    api.query.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
    open({ field: "artist", op: "eq", value: "a-50" });
    expect(screen.getByTestId("filter-sentence")).toHaveTextContent("Artist is ….");
    answer(insightsResult({ labels: { "a-50": "Low" } }));
    await waitFor(() => expect(screen.getByTestId("filter-sentence")).toHaveTextContent("Artist is Low."));
  });

  it("makes groups when they're asked for, and takes parts out with the focus on what's next", async () => {
    open({ all: [{ field: "year", op: "gte", value: 1990 }, { field: "explicit", op: "eq", value: false }] });
    await userEvent.click(screen.getByRole("button", { name: "Add a group" }));
    const group = screen.getByRole("group", { name: "Group 3" });
    await choose(within(group).getByRole("combobox", { name: "How these belong together" }), "None of these is true");
    await choose(within(group).getByRole("combobox", { name: "What" }), "Length");
    await userEvent.type(within(group).getByRole("textbox", { name: "Length (minutes:seconds)" }), "4:30");
    expect(screen.getByTestId("filter-sentence")).toHaveTextContent("Release year is at least 1990 and Explicit is no and not (Length is at least 4:30)");
    await userEvent.click(screen.getByRole("button", { name: "Remove condition 1" }));
    const left = screen.getAllByTestId("filter-condition")[0];
    expect(within(left).getByRole("combobox", { name: "What" })).toHaveFocus();
    await userEvent.click(screen.getByTestId("filter-apply"));
    expect(apply).toHaveBeenCalledWith({ all: [{ field: "explicit", op: "eq", value: false }, { not: { field: "duration", op: "gte", value: 270_000 } }] });
  });

  it("says when it's too long for the address", async () => {
    apply.mockReturnValue(false);
    open({ field: "explicit", op: "eq", value: true });
    await userEvent.click(screen.getByTestId("filter-apply"));
    expect(screen.getByRole("alert")).toHaveTextContent("too long");
    expect(close).not.toHaveBeenCalled();
  });

  it("removes the filter when nothing is left of it", async () => {
    open({ field: "explicit", op: "eq", value: true });
    await userEvent.click(screen.getByRole("button", { name: "Remove condition 1" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove the filter" }));
    expect(apply).toHaveBeenCalledWith(null);
  });
});

describe("saved filters", () => {
  it("are used, changed and kept", async () => {
    api.filters.mockResolvedValue({ items: [saved()] });
    api.updateFilter.mockImplementation(async (_id: string, body: { filters: FilterNode }) => saved({ filters: body.filters }));
    open();
    await userEvent.click(await screen.findByRole("button", { name: "Saved filters (1)" }));
    expect(screen.getByTestId("saved-filters")).toHaveTextContent("Artist is Hania Rani");
    await expectAccessible(screen.getByRole("dialog"));
    await userEvent.click(screen.getByRole("button", { name: "Use Old vinyl rips" }));
    expect(screen.getByTestId("filter-sentence")).toHaveTextContent("Artist is Hania Rani.");
    await choose(screen.getByRole("combobox", { name: "How" }), "is not");
    await userEvent.click(screen.getByRole("button", { name: "Save changes to “Old vinyl rips”" }));
    await waitFor(() => expect(api.updateFilter).toHaveBeenCalledWith("f1", { filters: { field: "artist", op: "ne", value: "a-9" } }));
  });

  it("are made with a name, and what the server refuses is at its condition", async () => {
    api.createFilter.mockRejectedValueOnce(refusal(422, "validation_error", { fields: { "filters.value": ["Release year goes from 0 to 3000"] } }));
    open({ field: "year", op: "gte", value: 1990 });
    await userEvent.click(await screen.findByTestId("filter-save"));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Give it a name.");
    await userEvent.type(screen.getByRole("textbox", { name: "Name of the filter" }), "Newer");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(within(screen.getByTestId("filter-condition")).getByRole("alert")).toHaveTextContent("Release year goes from 0 to 3000."));
    expect(api.createFilter).toHaveBeenCalledWith({ name: "Newer", dataset: "songs", filters: { field: "year", op: "gte", value: 1990 } });
  });

  it("can't be made by somebody who may only look", async () => {
    api.status.mockResolvedValue(insightsStatus({ can_create: false }));
    open({ field: "year", op: "gte", value: 1990 });
    await waitFor(() => expect(api.status).toHaveBeenCalled());
    expect(screen.queryByTestId("filter-save")).toBeNull();
  });

  it("are deleted after asking", async () => {
    api.filters.mockResolvedValue({ items: [saved({ missing: [{ field: "artist", entity: "artist", id: "a-9" }] }), saved({ id: "f2", name: "Second" })] });
    api.removeFilter.mockResolvedValue(undefined);
    open();
    await userEvent.click(await screen.findByTestId("filter-saved"));
    expect(screen.getByTestId("saved-filters")).toHaveTextContent("One thing it names is no longer in your library.");
    await userEvent.click(screen.getByRole("button", { name: "Delete Old vinyl rips" }));
    expect(api.removeFilter).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(api.removeFilter).toHaveBeenCalledWith("f1"));
  });
});

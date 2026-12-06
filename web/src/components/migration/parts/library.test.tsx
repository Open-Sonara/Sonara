import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { CsvFile } from "@/lib/migration/library";
import type { JobView, PlanView, SourceView } from "@/lib/migration/types";
import { LibraryOptions, SmartCompatibility } from "./library";

const updatePlan = vi.fn();
const source = vi.fn();
const updateSource = vi.fn();
const preview = vi.fn();
const previewAgain = vi.fn();
const plan = vi.fn();
const columns = vi.fn();

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["migration.use"] }) }));
vi.mock("@/lib/migration/api", async (original) => {
  const actual = await original<typeof import("@/lib/migration/api")>();
  return {
    ...actual,
    migrationApi: {
      ...actual.migrationApi,
      updatePlan: (id: string, body: unknown) => updatePlan(id, body),
      source: (id: string) => source(id),
      updateSource: (id: string, body: unknown) => updateSource(id, body),
      preview: (id: string) => preview(id),
      previewAgain: (id: string) => previewAgain(id),
      plan: (id: string) => plan(id),
    },
  };
});
vi.mock("@/lib/migration/library", async (original) => {
  const actual = await original<typeof import("@/lib/migration/library")>();
  return { ...actual, libraryApi: { columns: (id: string) => columns(id) } };
});

const PLAN_ID = "0193a2b4-0000-7000-8000-0000000000p1";
const SOURCE_ID = "0193a2b4-0000-7000-8000-0000000000s1";
const JOB_ID = "0193a2b4-0000-7000-8000-0000000000j1";
const UPLOAD = "0193a2b4-0000-7000-8000-0000000000u1";

function makePlan(over: Partial<PlanView> = {}): PlanView {
  return {
    id: PLAN_ID, owner_id: "me", source_id: SOURCE_ID, name: "From Navidrome", mode: "simple", wizard_step: "categories",
    categories: { playlists: { enabled: true, options: {} }, smart_playlists: { enabled: true, options: {} } }, media_mode: null, matching: {},
    metadata_policy: {}, playlist_conflict: "separate", automation_policy: { mode: "suppress" }, sync: {}, state: "draft", template_ref: null,
    cutover_at: null, created_at: "", updated_at: "", user_mappings: [], ...over,
  };
}

function makeSource(over: Partial<SourceView> = {}): SourceView {
  return {
    id: SOURCE_ID, adapter: "files", name: "My files", owner_id: "me", scope: "personal", base_url: null, account_ref: null, installation_id: null,
    detected_version: null, provider_account_id: null, storage_location_id: null, library_root_id: null, upload_ids: [UPLOAD],
    settings: { playlist_folder: "Imported" }, capabilities: null, capabilities_checked_at: null, state: "active", last_error: null, last_tested_at: null,
    created_at: "", updated_at: "", disconnected_at: null, credential: null, ...over,
  };
}

function makeJob(over: Partial<JobView> = {}): JobView {
  return {
    id: JOB_ID, kind: "import", state: "ready", step: "preview", waiting_for: null, plan_id: PLAN_ID, source_id: SOURCE_ID, owner_id: "me", counters: {},
    preview_at: "2026-12-06T10:00:00Z", preview_expires_at: null, approved_at: null, approved_by_id: null, started_at: null, finished_at: null,
    created_at: "", error: null, automation_policy: { mode: "suppress" }, open_reviews: 0, rollback_of_id: null, followup_reviewed_at: null, stages: [], ...over,
  };
}

const CSV: CsvFile = {
  upload_id: UPLOAD, name: "Liked.csv", delimiter: ",", headers: ["Kappale", "Esittäjä"], preset: null, columns: { artist: "Esittäjä" }, unused: ["Kappale"],
  known_columns: [], missing_title: true, sample: [{ artist: "M83" }],
};

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const Options = LibraryOptions.Component;
const Compatibility = SmartCompatibility.Component;

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  for (const fn of [updatePlan, source, updateSource, preview, previewAgain, plan, columns]) fn.mockReset();
});

describe("library data options", () => {
  it("is built for the six library data categories", () => {
    expect(LibraryOptions.available).toBe(true);
    expect(SmartCompatibility.available).toBe(true);
    expect([...LibraryOptions.categories].sort()).toEqual(["favorites", "follows", "playlists", "ratings", "smart_playlists", "tags"]);
  });

  it("changes the playlist conflict mode on the plan and the playlist options through the wizard", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    updatePlan.mockResolvedValue(makePlan({ playlist_conflict: "merge", updated_at: "2026-12-06T10:00:00Z" }));
    wrap(<Options category="playlists" value={{}} onChange={onChange} plan={makePlan()} source={makeSource({ adapter: "navidrome" })} canManage={false} />);
    const conflict = screen.getByRole("radiogroup", { name: "When you already have a playlist with the same name" });
    expect(within(conflict).getByRole("radio", { name: "Keep both" })).toBeChecked();
    await user.click(within(conflict).getByRole("radio", { name: "Merge" }));
    await waitFor(() => expect(updatePlan).toHaveBeenCalledWith(PLAN_ID, { playlist_conflict: "merge" }));
    await waitFor(() => expect(within(conflict).getByRole("radio", { name: "Merge" })).toBeChecked()); // the saved plan shows
    await user.click(screen.getByRole("switch", { name: "Keep folders" }));
    expect(onChange).toHaveBeenLastCalledWith({ folders: false });
    await user.click(screen.getByRole("radio", { name: "As in the source" }));
    expect(onChange).toHaveBeenLastCalledWith({ visibility: "keep" });
    expect(columns).not.toHaveBeenCalled(); // only playlist files have spreadsheet columns
  });

  it("asks for the title column of a spreadsheet and saves the correction beside the other settings", async () => {
    const user = userEvent.setup();
    columns.mockResolvedValue({ files: [CSV] });
    source.mockResolvedValue(makeSource({ settings: { playlist_folder: "Imported", csv_columns: { other: { title: "Name" } } } }));
    updateSource.mockResolvedValue(makeSource());
    wrap(<Options category="playlists" value={{}} onChange={vi.fn()} plan={makePlan()} source={makeSource()} canManage={false} />);
    const editor = await screen.findByTestId("csv-file");
    expect(within(editor).getByText(/Choose the column with the track titles/)).toBeInTheDocument();
    const save = within(editor).getByRole("button", { name: "Save columns" });
    expect(save).toBeDisabled();
    await user.click(within(editor).getByRole("combobox", { name: "Title" }));
    await user.click(screen.getByRole("option", { name: "Kappale" }));
    expect(save).toBeEnabled();
    await user.click(save);
    await waitFor(() => expect(updateSource).toHaveBeenCalled());
    const [id, body] = updateSource.mock.calls[0] as [string, { settings: Record<string, unknown> }];
    expect(id).toBe(SOURCE_ID);
    expect(body.settings.playlist_folder).toBe("Imported");
    const saved = (body.settings.csv_columns as Record<string, Record<string, string | null>>)[UPLOAD];
    expect(saved.title).toBe("Kappale");
    expect(saved.artist).toBe("Esittäjä");
    expect(saved.isrc).toBeNull();
    expect((body.settings.csv_columns as Record<string, unknown>).other).toEqual({ title: "Name" });
  });

  it("offers what happens to untranslatable smart playlist rules and favorites from ratings", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const { unmount } = wrap(<Options category="smart_playlists" value={{}} onChange={onChange} plan={makePlan()} source={null} canManage={false} />);
    const modes = screen.getByRole("radiogroup", { name: "When a smart playlist has rules Sonara can’t express" });
    expect(within(modes).getByRole("radio", { name: "Ask me in the review queue" })).toBeChecked();
    await user.click(within(modes).getByRole("radio", { name: "Create it without those rules" }));
    expect(onChange).toHaveBeenLastCalledWith({ untranslatable: "exclude" });
    unmount();

    wrap(<Options category="ratings" value={{ favorite_from_rating_at_least: 4 }} onChange={onChange} plan={makePlan()} source={null} canManage={false} />);
    const threshold = screen.getByRole("combobox", { name: "Also add favorites from ratings" });
    expect(threshold).toHaveTextContent("Tracks rated 4 stars or more");
    await user.click(threshold);
    await user.click(screen.getByRole("option", { name: "Don’t add favorites from ratings" }));
    expect(onChange).toHaveBeenLastCalledWith({});
  });
});

describe("smart playlist compatibility", () => {
  const ROWS = [
    { source_id: "a", name: "Loved rock", format: "nsp", outcome: "smart", mode: "keep", entries: 0, conditions: 2, translated: 2, untranslated: [], notes: ["A genre includes its sub-genres in Sonara."], can_create_without: true, sort: "play_count", sort_direction: "desc", limit_tracks: 50 },
    { source_id: "b", name: "Live", format: "nsp", outcome: "review", mode: "keep", entries: 0, conditions: 2, translated: 1, untranslated: ["comment contains live"], notes: [], can_create_without: true },
    { source_id: "c", name: "Most Played", format: "snapshot", outcome: "snapshot", mode: "keep", entries: 25 },
  ];

  function withPreview() {
    preview.mockResolvedValue({ job_id: JOB_ID, fingerprint: "f", expires_at: "", preview: { categories: { smart_playlists: { records: 3, unavailable: null, details: { compatibility: ROWS, smart: 1, review: 1, snapshots: 1, complete: true, untranslatable: "keep" } } } } });
  }

  it("lists what translates and what will happen, and saves a per-playlist choice before the preview is made again", async () => {
    const user = userEvent.setup();
    withPreview();
    plan.mockResolvedValue(makePlan());
    updatePlan.mockResolvedValue(makePlan());
    previewAgain.mockResolvedValue(makeJob({ state: "queued" }));
    wrap(<Compatibility job={makeJob()} canManage={false} />);
    const table = await screen.findByRole("table");
    expect(within(table).getByText("Loved rock")).toBeInTheDocument();
    expect(within(table).getByText("Sorted by play count, descending; at most 50 tracks")).toBeInTheDocument();
    expect(within(table).getByText("comment contains live")).toBeInTheDocument();
    expect(within(table).getByText(/its current 25 tracks are imported/)).toBeInTheDocument();
    expect(screen.getByText("Waits for your decision: 1")).toBeInTheDocument();
    const choice = await screen.findByRole("combobox", { name: "What happens to Live" });
    await user.click(choice);
    expect(screen.queryByRole("option", { name: "Import its current tracks instead" })).toBeNull(); // no tracks to snapshot
    await user.click(screen.getByRole("option", { name: "Create it without those rules" }));
    await waitFor(() => expect(previewAgain).toHaveBeenCalledWith(JOB_ID));
    expect(updatePlan).toHaveBeenCalledWith(PLAN_ID, { categories: { playlists: { enabled: true, options: {} }, smart_playlists: { enabled: true, options: { per_playlist: { b: "exclude" } } } } });
  });

  it("is read-only once the migration was approved, and says when there's nothing to show", async () => {
    withPreview();
    wrap(<Compatibility job={makeJob({ state: "completed" })} canManage />);
    await screen.findByRole("table");
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(plan).not.toHaveBeenCalled();
  });

  it("waits for the preview", () => {
    wrap(<Compatibility job={makeJob({ preview_at: null, state: "queued" })} canManage={false} />);
    expect(screen.getByText("The table of smart playlist rules appears with the preview.")).toBeInTheDocument();
    expect(preview).not.toHaveBeenCalled();
  });

  it("says when the migration doesn't import smart playlists", async () => {
    preview.mockResolvedValue({ job_id: JOB_ID, fingerprint: "f", expires_at: "", preview: { categories: {} } });
    wrap(<Compatibility job={makeJob({ state: "completed" })} canManage={false} />);
    expect(await screen.findByText("This migration doesn’t import smart playlists.")).toBeInTheDocument();
  });
});

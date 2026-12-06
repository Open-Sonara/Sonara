import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { MediaSummary, PathSuggestions, PathValidation } from "@/lib/migration/adopt";
import type { JobView, PlanView, SourceView } from "@/lib/migration/types";
import { MediaModes, MediaResult, PathMappings } from "./adopt";

let permissions: string[] = ["migration.use", "migration.manage", "storage.manage"];
const libraries = vi.fn();
const suggestions = vi.fn();
const validate = vi.fn();
const media = vi.fn();
const replicate = vi.fn();
const updatePlan = vi.fn();
const pathMappings = vi.fn();
const setPathMappings = vi.fn();
const providers = vi.fn();
const locations = vi.fn();
const roots = vi.fn();

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("next/link", () => ({ default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} {...rest}>{children}</a> }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/migration/adopt", async (original) => {
  const actual = await original<typeof import("@/lib/migration/adopt")>();
  return {
    ...actual,
    adoptApi: {
      libraries: (id: string) => libraries(id),
      suggestions: (id: string) => suggestions(id),
      validate: (id: string) => validate(id),
      media: (id: string) => media(id),
      replicate: (id: string) => replicate(id),
    },
  };
});
vi.mock("@/lib/migration/api", async (original) => {
  const actual = await original<typeof import("@/lib/migration/api")>();
  return {
    ...actual,
    migrationApi: {
      ...actual.migrationApi,
      updatePlan: (id: string, body: unknown) => updatePlan(id, body),
      pathMappings: (id: string) => pathMappings(id),
      setPathMappings: (id: string, items: unknown) => setPathMappings(id, items),
      providers: () => providers(),
    },
  };
});
vi.mock("@/lib/storage/api", async (original) => {
  const actual = await original<typeof import("@/lib/storage/api")>();
  return { ...actual, storageApi: { ...actual.storageApi, locations: () => locations() } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, libraryApi: { ...actual.libraryApi, roots: () => roots() } };
});

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const SOURCE: SourceView = {
  id: "src-1", adapter: "plex", name: "Living room Plex", owner_id: "me", scope: "server", base_url: "http://plex.lan:32400",
  account_ref: null, installation_id: null, detected_version: null, provider_account_id: null, storage_location_id: null,
  library_root_id: null, upload_ids: [], settings: {}, capabilities: null, capabilities_checked_at: null, state: "active",
  last_error: null, last_tested_at: null, created_at: "2026-12-06T10:00:00Z", updated_at: "2026-12-06T10:00:00Z",
  disconnected_at: null, credential: null,
};

function planWith(categories: PlanView["categories"]): PlanView {
  return {
    id: "plan-1", owner_id: "me", source_id: SOURCE.id, name: "From Plex", mode: "advanced", wizard_step: "libraries", categories,
    media_mode: null, matching: {}, metadata_policy: {}, playlist_conflict: "separate", automation_policy: { mode: "suppress" }, sync: {},
    state: "draft", template_ref: null, cutover_at: null, created_at: "2026-12-06T10:00:00Z", updated_at: "2026-12-06T10:00:00Z", user_mappings: [],
  };
}

const PLAN = planWith({ media: { enabled: true, options: {} }, playlists: { enabled: true, options: {} } });

function job(categories: string[]): JobView {
  return {
    id: "job-1", kind: "import", state: "completed", step: null, waiting_for: null, plan_id: PLAN.id, source_id: SOURCE.id, owner_id: "me",
    counters: {}, preview_at: null, preview_expires_at: null, approved_at: null, approved_by_id: null, started_at: null, finished_at: null,
    created_at: "2026-12-06T10:00:00Z", error: null, automation_policy: { mode: "suppress" }, open_reviews: 0, rollback_of_id: null, followup_reviewed_at: null,
    stages: categories.map((category, position) => ({ category: category as never, stage: "apply", position, state: "completed", counters: {}, failures: 0, error: null, started_at: null, finished_at: null })),
  };
}

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const LOCAL = { id: "loc-local", name: "Archive", enabled: true, mode: "read_write", provider: { id: "p1", name: "Disk", kind: "local", flavor: "folder" } };
const CLOUD = { id: "loc-cloud", name: "R2", enabled: true, mode: "read_write", provider: { id: "p2", name: "Cloudflare", kind: "s3", flavor: "r2" } };

beforeEach(() => {
  permissions = ["migration.use", "migration.manage", "storage.manage"];
  libraries.mockReset().mockResolvedValue({
    items: [
      { source_id: "1", name: "Music", kind: "artist", paths: ["D:\\Media\\Music"], item_count: 1200 },
      { source_id: "2", name: "Audiobooks", kind: "artist", paths: ["D:\\Media\\Books"], item_count: 40 },
    ],
  });
  locations.mockReset().mockResolvedValue({ items: [LOCAL, CLOUD, { ...LOCAL, id: "off", name: "Old", enabled: false }] });
  updatePlan.mockReset().mockImplementation((_id: string, body: Partial<PlanView>) => Promise.resolve({ ...PLAN, ...body }));
  providers.mockReset().mockResolvedValue({ items: [{ id: "plex", media: "paths" }, { id: "spotify", media: "none" }] });
  pathMappings.mockReset().mockResolvedValue({ items: [] });
  setPathMappings.mockReset().mockImplementation((_id: string, items: unknown[]) => Promise.resolve({ items: items.map((item, position) => ({ ...(item as object), id: `m${position}`, position })) }));
  roots.mockReset().mockResolvedValue({ items: [{ id: "root-1", name: "Main library", path: "/music", read_only: false }, { id: "root-2", name: "NAS", path: "/nas", read_only: true }] });
  suggestions.mockReset();
  validate.mockReset();
  media.mockReset();
  replicate.mockReset();
});

describe("MediaModes", () => {
  it("is built and only for administrators", () => {
    expect(MediaModes).toMatchObject({ available: true, owner: "MA", permission: "migration.manage" });
    expect(PathMappings).toMatchObject({ available: true, owner: "MA", permission: "migration.manage" });
  });

  it("says when audio files aren't part of the plan", () => {
    wrap(<MediaModes.Component plan={planWith({ playlists: { enabled: true, options: {} } })} source={SOURCE} canManage />);
    expect(screen.getByText(/Audio files aren’t part of this plan/)).toBeInTheDocument();
    expect(libraries).not.toHaveBeenCalled();
  });

  it("explains the default mode in plain words and lists the source's libraries", async () => {
    wrap(<MediaModes.Component plan={PLAN} source={SOURCE} canManage />);
    expect(screen.getByText(/Sonara never changes, renames or deletes a file there/)).toBeInTheDocument();
    const list = await screen.findByRole("list", { name: "The source’s libraries" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(within(list).getByRole("checkbox", { name: "Music" })).toBeChecked();
    expect(screen.getByText("1,200 items")).toBeInTheDocument();
    expect(screen.queryByText("Copy to")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save media choices" })).toBeDisabled();
  });

  it("asks for a destination for copies and saves per-library choices into the plan", async () => {
    const user = userEvent.setup();
    const onSaved = vi.fn();
    wrap(<MediaModes.Component plan={PLAN} source={SOURCE} canManage onSaved={onSaved} />);
    await screen.findByRole("list", { name: "The source’s libraries" });
    await user.click(screen.getByRole("checkbox", { name: "Audiobooks" }));
    await user.click(screen.getByRole("combobox", { name: "Mode for Music" }));
    await user.click(await screen.findByRole("option", { name: "Copy" }));
    expect(screen.getByText(/The originals stay where they are, untouched/)).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Choose the storage location the files are copied to.");
    await user.click(screen.getByRole("combobox", { name: "Copy to" }));
    expect(screen.queryByRole("option", { name: /Old/ })).not.toBeInTheDocument(); // turned off: not offered
    await user.click(await screen.findByRole("option", { name: "Archive (this server)" }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save media choices" }));
    await waitFor(() => expect(updatePlan).toHaveBeenCalledTimes(1));
    expect(updatePlan).toHaveBeenCalledWith("plan-1", {
      categories: {
        playlists: { enabled: true, options: {} },
        media: { enabled: true, media_mode: "read_only", options: { libraries: { "1": { mode: "copy" } }, location_id: "loc-local", verify: "checksum" } },
      },
    });
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
  });

  it("needs the move authorization, and a cloud location for cloud copies", async () => {
    const user = userEvent.setup();
    wrap(<MediaModes.Component plan={planWith({ media: { enabled: true, options: { location_id: "loc-local" } } })} source={SOURCE} canManage />);
    await screen.findByRole("list", { name: "The source’s libraries" });
    await user.click(screen.getByRole("combobox", { name: "What happens to the files" }));
    await user.click(await screen.findByRole("option", { name: "Move" }));
    expect(await screen.findAllByText(/authorize it first/)).toHaveLength(2);
    await user.click(screen.getByRole("checkbox", { name: "Authorize deleting originals" }));
    expect(screen.queryByText(/authorize it first/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("combobox", { name: "What happens to the files" }));
    await user.click(await screen.findByRole("option", { name: "Cloud copy" }));
    expect(screen.getAllByText(/cloud mode copies to a cloud location/)).toHaveLength(2);
    expect(screen.queryByRole("checkbox", { name: "Authorize deleting originals" })).not.toBeInTheDocument();
  });

  it("tells people who don't manage storage that copies need someone who does", async () => {
    permissions = ["migration.use", "migration.manage"];
    wrap(<MediaModes.Component plan={planWith({ media: { enabled: true, media_mode: "copy", options: {} } })} source={SOURCE} canManage />);
    expect(await screen.findByRole("note")).toHaveTextContent(/only people who manage storage can choose/);
    expect(locations).not.toHaveBeenCalled();
  });

  it("is read-only while disabled and says when the source can't be read", async () => {
    libraries.mockReset().mockRejectedValue(new Error("The source didn't answer"));
    wrap(<MediaModes.Component plan={PLAN} source={SOURCE} canManage disabled />);
    expect(await screen.findByText("Couldn’t read the source’s libraries")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save media choices" })).not.toBeInTheDocument();
  });
});

describe("PathMappings", () => {
  it("has nothing to map for folder and bucket sources, or sources without file paths", async () => {
    const { unmount } = wrap(<PathMappings.Component source={{ ...SOURCE, adapter: "filesystem" }} canManage />);
    expect(screen.getByText(/there’s nothing to map/)).toBeInTheDocument();
    expect(providers).not.toHaveBeenCalled();
    unmount();
    wrap(<PathMappings.Component source={{ ...SOURCE, adapter: "spotify" }} canManage />);
    expect(await screen.findByText(/doesn’t report where its files are/)).toBeInTheDocument();
  });

  it("adds, checks and saves a mapping", async () => {
    const user = userEvent.setup();
    wrap(<PathMappings.Component source={SOURCE} canManage />);
    expect(await screen.findByText("No path mappings yet.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Add a mapping/ }));
    const row = screen.getByRole("listitem", { name: "Mapping 1" });
    await user.type(within(row).getByRole("textbox", { name: "Folder on the source" }), "D:\\Media");
    expect(within(row).getByRole("alert")).toHaveTextContent("Choose the Sonara library this folder is in.");
    expect(screen.getByRole("button", { name: "Save mappings" })).toBeDisabled();
    await user.click(within(row).getByRole("combobox", { name: "Sonara library" }));
    await user.click(await screen.findByRole("option", { name: "NAS (read-only)" }));
    await user.type(within(row).getByRole("textbox", { name: /Folder inside the library/ }), "plex");
    expect(screen.getByRole("button", { name: /Check a sample of paths/ })).toBeDisabled(); // unsaved changes
    await user.click(screen.getByRole("button", { name: "Save mappings" }));
    await waitFor(() => expect(setPathMappings).toHaveBeenCalledTimes(1));
    expect(setPathMappings).toHaveBeenCalledWith("src-1", [{ source_prefix: "D:\\Media", style: "windows", case_insensitive: true, unicode_form: "nfc", library_root_id: "root-2", dest_prefix: "plex" }]);
    const result: PathValidation = {
      sampled: 3, mapped: 1, unmapped: 1, missing: 1, refused: 1, ambiguous: 0, catalogued: 1, libraries: 1, note: null,
      examples: [
        { path: "E:\\Other\\x.mp3", state: "refused" },
        { path: "D:\\Media\\gone.mp3", state: "missing", library_root_id: "root-2", relative_path: "plex/gone.mp3" },
        { path: "D:\\Media\\a.mp3", state: "mapped", library_root_id: "root-2", relative_path: "plex/a.mp3" },
      ],
    };
    validate.mockResolvedValue(result);
    await user.click(await screen.findByRole("button", { name: /Check a sample of paths/ }));
    const checked = await screen.findByTestId("migration-path-validation");
    expect(checked).toHaveTextContent("1 of 3 sampled files resolve, 1 point where there's no file, 1 aren't covered by a mapping.");
    expect(within(checked).getByText("Leaves its library")).toBeInTheDocument();
    expect(within(checked).getByText("No file there")).toBeInTheDocument();
    expect(within(checked).getByText(/→ NAS \/ plex\/a\.mp3/)).toBeInTheDocument();
  });

  it("doesn't offer to read a disconnected source", async () => {
    pathMappings.mockResolvedValue({ items: [{ id: "m0", position: 0, source_prefix: "/data/music", style: "posix", case_insensitive: false, unicode_form: "nfc", library_root_id: "root-1", dest_prefix: "" }] });
    wrap(<PathMappings.Component source={{ ...SOURCE, state: "disconnected" }} canManage />);
    expect(await screen.findByRole("listitem", { name: "Mapping 1" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Folder on the source" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Suggest from the source’s folders/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Check a sample of paths/ })).toBeDisabled();
    expect(screen.getByText(/reconnect it to check its paths/)).toBeInTheDocument();
  });

  it("offers suggestions from the source's folders on request", async () => {
    const user = userEvent.setup();
    const found: PathSuggestions = {
      folders: 2,
      survey: null,
      items: [
        { source_prefix: "D:\\Media\\Music", style: "windows", case_insensitive: true, unicode_form: "nfc", library_root_id: "root-1", library_name: "Main library", dest_prefix: "", reason: "The library folder ends with the same folder names (Music)." },
        { source_prefix: "D:\\Media\\Books", style: "windows", case_insensitive: true, unicode_form: "nfc", reason: "No library folder looks like it: choose the library this folder is in." },
      ],
    };
    suggestions.mockResolvedValue(found);
    wrap(<PathMappings.Component source={SOURCE} canManage />);
    await screen.findByText("No path mappings yet.");
    expect(suggestions).not.toHaveBeenCalled(); // reading the source waits for the person to ask
    await user.click(screen.getByRole("button", { name: /Suggest from the source’s folders/ }));
    const offered = await screen.findByRole("list", { name: "Suggested mappings" });
    expect(within(offered).getByText("→ Main library")).toBeInTheDocument();
    expect(within(offered).getByText("No library chosen yet")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add mapping for D:\\Media\\Music" }));
    expect(screen.getByRole("listitem", { name: "Mapping 1" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add mapping for D:\\Media\\Music" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save mappings" })).toBeEnabled();
  });
});

describe("MediaResult", () => {
  const SUMMARY: MediaSummary = {
    phase: "done",
    libraries: [
      { key: "1", name: "Music", mode: "read_only", library_root_id: "root-2", library_name: "NAS", sub_path: "plex", created: false, read_only: true, location_id: null, note: "The library “NAS” covers this folder: only that folder is scanned." },
      { key: "2", name: "Audiobooks", mode: "metadata_only", library_root_id: null, library_name: null, sub_path: null, created: false, read_only: null, location_id: null, note: null },
    ],
    scans: [{ library_root_id: "root-2", library_name: "NAS", sub_path: "plex", scan_id: "scan-1", state: "completed", files_added: 10, files_updated: 0, files_moved: 2, files_missing: 0 }],
    transfers: [{ library: "1", name: "Music", mode: "copy", location_id: "loc-local", location_name: "Archive", storage_job_id: "sj-1", state: "completed", items_total: 10, items_done: 10, items_failed: 0, bytes_done: 2048, error: null }],
    files_linked: 10,
    reviews_added: 1,
    reviews_over: 0,
    replication: { available: true, on_import_rules: true, approved: null },
  };

  it("renders nothing for a job without audio files", () => {
    const { container } = wrap(<MediaResult.Component job={job(["playlists"])} canManage />);
    expect(container).toBeEmptyDOMElement();
    expect(media).not.toHaveBeenCalled();
  });

  it("shows the libraries, scans and copies, and approves the replication held back", async () => {
    const user = userEvent.setup();
    media.mockResolvedValue(SUMMARY);
    replicate.mockResolvedValue({ at: "2026-12-06T12:00:00Z", by_id: "me", files: 10, replicated: 10, variants: 0 });
    wrap(<MediaResult.Component job={job(["media"])} canManage />);
    const view = await screen.findByTestId("migration-media-result");
    expect(view).toHaveTextContent("Done · 10 files linked · 1 paths to review");
    expect(within(view).getByText("In “NAS” / plex")).toBeInTheDocument();
    expect(within(view).getByText(/no file is adopted/)).toBeInTheDocument();
    expect(within(view).getByText("10 added, 2 moved, 0 missing")).toBeInTheDocument();
    expect(within(view).getByRole("link", { name: "Open the storage job" })).toHaveAttribute("href", "/settings/storage/migrations/sj-1");
    await user.click(within(view).getByRole("button", { name: "Approve replication" }));
    await waitFor(() => expect(replicate).toHaveBeenCalledWith("job-1"));
  });

  it("leaves the approval to people who manage storage", async () => {
    permissions = ["migration.use", "migration.manage"];
    media.mockResolvedValue(SUMMARY);
    wrap(<MediaResult.Component job={job(["media"])} canManage />);
    expect(await screen.findByText("Someone who manages storage can approve it.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve replication" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Open the storage job" })).not.toBeInTheDocument();
  });
});

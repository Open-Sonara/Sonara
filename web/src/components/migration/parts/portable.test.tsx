import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { JobView, PlanView, SourceView } from "@/lib/migration/types";
import { BundleUpload, Cutover, Report, Rollback, Sync } from "./portable";

const api = vi.hoisted(() => ({
  bundleSummary: vi.fn(),
  rollbackPreview: vi.fn(),
  rollback: vi.fn(),
  report: vi.fn(),
  diagnostics: vi.fn(),
  cutover: vi.fn(),
  markCutOver: vi.fn(),
  syncNow: vi.fn(),
  setSync: vi.fn(),
}));
const uploadFile = vi.fn();
const deleteUpload = vi.fn();
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

vi.mock("next/navigation", () => ({ useRouter: () => router }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["migration.use"] }) }));
vi.mock("@/lib/migration/portable", async (original) => {
  const actual = await original<typeof import("@/lib/migration/portable")>();
  return { ...actual, portableApi: api };
});
vi.mock("@/lib/migration/api", async (original) => {
  const actual = await original<typeof import("@/lib/migration/api")>();
  return { ...actual, migrationApi: { ...actual.migrationApi, uploadFile: (...args: unknown[]) => uploadFile(...args), deleteUpload: (id: string) => deleteUpload(id) } };
});

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const ID = "0193a2b4-0000-7000-8000-000000000001";
const SYNC_JOB = "0193a2b4-0000-7000-8000-0000000000f1";
const ROLLBACK_JOB = "0193a2b4-0000-7000-8000-0000000000f2";
const UPLOAD = { id: ID, filename: "home.sonara-migration.zip", size_bytes: 2048, sha256: null, detected_kind: "zip", state: "ready", created_at: "2026-12-06T10:00:00Z", expires_at: null };

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

function job(over: Partial<JobView> = {}): JobView {
  return {
    id: ID, kind: "import", state: "completed", step: "finalize", waiting_for: null, plan_id: ID, source_id: ID, owner_id: "me", counters: {},
    preview_at: null, preview_expires_at: null, approved_at: null, approved_by_id: null, started_at: null, finished_at: null,
    created_at: "2026-12-06T10:00:00Z", error: null, automation_policy: {}, open_reviews: 0, rollback_of_id: null, followup_reviewed_at: null, stages: [], ...over,
  };
}

function plan(over: Partial<PlanView> = {}): PlanView {
  return {
    id: ID, owner_id: "me", source_id: ID, name: "From Jellyfin", mode: "simple", wizard_step: null, categories: {}, media_mode: null, matching: {},
    metadata_policy: {}, playlist_conflict: "separate", automation_policy: { mode: "suppress" } as PlanView["automation_policy"], sync: {}, state: "ready",
    template_ref: null, cutover_at: null, created_at: "2026-12-06T10:00:00Z", updated_at: "2026-12-06T10:00:00Z", user_mappings: [], ...over,
  };
}

function source(over: Partial<SourceView> = {}): SourceView {
  return {
    id: ID, adapter: "jellyfin", name: "Jellyfin", owner_id: "me", scope: "personal", base_url: "https://jf.example", account_ref: null,
    installation_id: null, detected_version: null, provider_account_id: null, storage_location_id: null, library_root_id: null, upload_ids: [],
    settings: {}, capabilities: null, capabilities_checked_at: null, state: "active", last_error: null, last_tested_at: null,
    created_at: "2026-12-06T10:00:00Z", updated_at: "2026-12-06T10:00:00Z", disconnected_at: null, credential: null, ...over,
  };
}

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  router.push.mockReset();
  toasts.success.mockReset();
  toasts.error.mockReset();
  uploadFile.mockReset().mockResolvedValue(UPLOAD);
  deleteUpload.mockReset().mockResolvedValue(undefined);
});

describe("Sonara bundle upload", () => {
  it("shows what the bundle holds before it's used", async () => {
    api.bundleSummary.mockResolvedValue({
      format_version: 1, sonara_version: "1.10.0", scope: "personal", exported_at: "2026-12-05T09:00:00Z", categories: ["playlists", "history"],
      counts: { playlists: 12, history: 3400 }, accounts: 0, media_files: 0, from_this_server: true, encrypted: false,
    });
    const onUploaded = vi.fn();
    wrap(<BundleUpload.Component onUploaded={onUploaded} />);
    await userEvent.upload(screen.getByLabelText("Bundle file"), new File(["PK"], "home.sonara-migration.zip", { type: "application/zip" }));
    await userEvent.click(screen.getByRole("button", { name: "Upload and check" }));
    expect(await screen.findByText("One person’s own data")).toBeInTheDocument();
    expect(screen.getByText("3,400")).toBeInTheDocument();
    expect(screen.getByText(/exported from this server/)).toBeInTheDocument();
    expect(onUploaded).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Use this bundle" }));
    expect(onUploaded).toHaveBeenCalledWith(UPLOAD);
    expect(api.bundleSummary).toHaveBeenCalledWith(ID);
  });

  it("explains a file it can't read and removes the useless upload", async () => {
    api.bundleSummary.mockRejectedValue(new ApiError({ status: 422, code: "unreadable_file", message: "A file in the bundle changed after it was exported." }));
    const onUploaded = vi.fn();
    wrap(<BundleUpload.Component onUploaded={onUploaded} />);
    await userEvent.upload(screen.getByLabelText("Bundle file"), new File(["PK"], "bad.zip"));
    await userEvent.click(screen.getByRole("button", { name: "Upload and check" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Sonara can’t read this file as a migration bundle");
    expect(alert).toHaveTextContent("changed after it was exported");
    expect(deleteUpload).toHaveBeenCalledWith(ID);
    expect(onUploaded).not.toHaveBeenCalled();
  });

  it("treats a check that fails as an error, never as a bundle to use unchecked", async () => {
    api.bundleSummary.mockRejectedValue(new ApiError({ status: 404, code: "not_found", message: "This upload has no file." }));
    const onUploaded = vi.fn();
    wrap(<BundleUpload.Component onUploaded={onUploaded} />);
    await userEvent.upload(screen.getByLabelText("Bundle file"), new File(["PK"], "gone.zip"));
    await userEvent.click(screen.getByRole("button", { name: "Upload and check" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t upload and check the bundle");
    expect(screen.queryByRole("button", { name: "Use this bundle" })).toBeNull();
    expect(screen.queryByText(/checked when you connect it/)).toBeNull();
    expect(deleteUpload).not.toHaveBeenCalled();
  });
});

describe("rollback", () => {
  const PREVIEW = {
    job_id: ID, rollbackable: true, blocked: null, blocked_reason: null, entries: 5, classified: 5, complete: true, removed: 3, restored: 1, unlinked: 0,
    kept_modified: 1, kept_referenced: 0, review: 0, by_table: { playlists: { removed: 2, kept_modified: 1 }, user_preferences: { restored: 1 } },
    unclassified_by_table: {}, events: { count: 0, removable: true }, aggregates: 0, storage_jobs: 0, examples: {}, notes: ["Source files and the source itself are never touched."],
  };

  it("previews, then rolls back after confirming", async () => {
    api.rollbackPreview.mockResolvedValue(PREVIEW);
    api.rollback.mockResolvedValue(job({ id: ROLLBACK_JOB, kind: "rollback", state: "queued" }));
    wrap(<Rollback.Component job={job()} canManage={false} />);
    await userEvent.click(screen.getByRole("button", { name: "Preview rollback" }));
    expect(await screen.findByText("3 items removed, 1 restored, 1 kept.")).toBeInTheDocument();
    const table = screen.getByRole("table");
    expect(within(table).getByRole("rowheader", { name: "Playlists" })).toBeInTheDocument();
    expect(within(table).getByRole("columnheader", { name: "Kept: changed since" })).toBeInTheDocument();
    expect(api.rollback).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Roll back" }));
    const dialog = await screen.findByRole("alertdialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Roll back" }));
    await waitFor(() => expect(api.rollback).toHaveBeenCalledWith(ID));
    // the rollback is a job of its own: its page shows the progress
    await waitFor(() => expect(router.push).toHaveBeenCalledWith(`/migration/jobs/${ROLLBACK_JOB}`));
    expect(toasts.success).toHaveBeenCalledWith("Rollback started.");
  });

  it("says why it can't roll back instead of offering the button", async () => {
    api.rollbackPreview.mockResolvedValue({ ...PREVIEW, rollbackable: false, blocked: "nothing_left", blocked_reason: "Nothing is left to roll back.", by_table: {} });
    wrap(<Rollback.Component job={job({ state: "rolled_back" })} canManage />);
    await userEvent.click(screen.getByRole("button", { name: "Preview rollback" }));
    expect(await screen.findByText("Nothing is left to roll back.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Roll back" })).toBeDisabled();
  });

  it("isn't offered for a running job, someone else's job, or an export", () => {
    const { unmount } = wrap(<Rollback.Component job={job({ state: "running" })} canManage />);
    expect(screen.getByText(/once it has finished or been cancelled/)).toBeInTheDocument();
    unmount();
    const other = wrap(<Rollback.Component job={job({ owner_id: "someone" })} canManage={false} />);
    expect(screen.getByText(/Only the person who ran this migration/)).toBeInTheDocument();
    other.unmount();
    wrap(<Rollback.Component job={job({ kind: "export_bundle" })} canManage />);
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("report", () => {
  it("shows the outcome, the categories and the downloads", async () => {
    api.report.mockResolvedValue({
      job: job(),
      journal: {},
      report: {
        state: "completed", kind: "import", outcome: "completed_with_errors", final: true, source: { name: "Jellyfin" },
        summary: ["Imported 40 of 42 playlist entries."],
        totals: { imported: 40, failed: 2 },
        categories: [{ category: "playlists", label: "Playlists", state: "completed_with_errors", level: "full", counters: { imported: 40, matched: 38, skipped: 0, failed: 2 }, errors: [], failures: 2 }],
        failures: [{ category: "playlists", stage: "apply", key: "Road trip #4", reason: "no match" }],
        removed_at_source: { playlists: 1 },
        reviews: { open: 3, by_kind: {} },
        warnings: [],
        errors: [],
      },
    });
    wrap(<Report.Component job={job()} canManage={false} />);
    expect(await screen.findByText("Completed with problems")).toBeInTheDocument();
    expect(screen.getByText("Imported 40 of 42 playlist entries.")).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "Playlists" })).toBeInTheDocument();
    expect(screen.getByText(/Road trip #4/)).toBeInTheDocument();
    expect(screen.getByText("Removed at the source since the import")).toBeInTheDocument();
    expect(screen.getByText("3 items are waiting in the review queue.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Download CSV" })).toHaveAttribute("href", `/api/v1/migration/jobs/${ID}/report.csv`);
    expect(screen.getByRole("button", { name: "Download JSON" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Diagnostic export" })).toBeInTheDocument();
  });
});

describe("cutover", () => {
  it("lists the checklist and marks the plan as cut over after confirming", async () => {
    api.cutover.mockResolvedValue({
      items: [
        { key: "media", label: "Audio files", state: "ok", detail: "All 12 recordings from this source have a playable file." },
        { key: "reviews", label: "Open reviews", state: "attention", detail: "2 items wait in the review queue." },
      ],
    });
    api.markCutOver.mockResolvedValue(plan({ cutover_at: "2026-12-06T12:00:00Z" }));
    const onSaved = vi.fn();
    wrap(<Cutover.Component plan={plan()} source={source()} canManage={false} onSaved={onSaved} />);
    expect(await screen.findByText("Audio files")).toBeInTheDocument();
    expect(screen.getByText("Look first")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Final sync" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Mark as cut over" }));
    const dialog = await screen.findByRole("alertdialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Mark as cut over" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(api.markCutOver).toHaveBeenCalledWith(ID);
  });

  it("opens the final sync's job, or the synchronization already in progress", async () => {
    api.cutover.mockResolvedValue({ items: [] });
    api.syncNow.mockResolvedValueOnce(job({ id: SYNC_JOB, kind: "sync", state: "queued" }));
    wrap(<Cutover.Component plan={plan()} source={source()} canManage />);
    await userEvent.click(await screen.findByRole("button", { name: "Final sync" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith(`/migration/jobs/${SYNC_JOB}`));
    expect(toasts.success).toHaveBeenCalledWith("Final sync started. Approve its preview to apply it.");

    api.syncNow.mockRejectedValueOnce(
      new ApiError({ status: 409, code: "conflict", message: "Another migration of this source is in progress.", details: { reason: "job_active", job_id: ROLLBACK_JOB } }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Final sync" }));
    await waitFor(() => expect(router.push).toHaveBeenLastCalledWith(`/migration/jobs/${ROLLBACK_JOB}`));
    expect(toasts.error).toHaveBeenCalledWith("A synchronization from this source is already in progress.");
  });

  it("offers no final sync for a disconnected source", async () => {
    api.cutover.mockResolvedValue({ items: [] });
    wrap(<Cutover.Component plan={plan()} source={source({ state: "disconnected" })} canManage />);
    await waitFor(() => expect(api.cutover).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Final sync" })).toBeNull();
  });
});

describe("synchronization", () => {
  it("saves a schedule and synchronizes now", async () => {
    api.setSync.mockResolvedValue(plan({ sync: { mode: "scheduled", interval_hours: 6 } }));
    api.syncNow.mockResolvedValue(job({ kind: "sync", state: "queued" }));
    const onSaved = vi.fn();
    wrap(<Sync.Component plan={plan()} source={source()} canManage={false} onSaved={onSaved} />);
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.click(screen.getByRole("radio", { name: "On a schedule" }));
    const hours = screen.getByLabelText("Every");
    await userEvent.clear(hours);
    await userEvent.type(hours, "6");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.setSync).toHaveBeenCalledWith(ID, { mode: "scheduled", interval_hours: 6 }));
    expect(onSaved).toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Synchronize now" }));
    await waitFor(() => expect(api.syncNow).toHaveBeenCalledWith(ID));
    // the sync's preview is approved on its job's page
    await waitFor(() => expect(router.push).toHaveBeenCalledWith(`/migration/jobs/${ID}`));
  });

  it("says why a sync couldn't start without leaving the page", async () => {
    api.syncNow.mockRejectedValue(new ApiError({ status: 409, code: "conflict", message: "This source is disconnected. Connect it again first." }));
    wrap(<Sync.Component plan={plan()} source={source()} canManage />);
    await userEvent.click(screen.getByRole("button", { name: "Synchronize now" }));
    await waitFor(() => expect(toasts.error).toHaveBeenCalledWith("This source is disconnected. Connect it again first."));
    expect(router.push).not.toHaveBeenCalled();
  });

  it("refuses an interval out of range", async () => {
    wrap(<Sync.Component plan={plan({ sync: { mode: "scheduled", interval_hours: 24 } })} source={source()} canManage />);
    const hours = screen.getByLabelText("Every");
    await userEvent.clear(hours);
    await userEvent.type(hours, "800");
    expect(screen.getByRole("alert")).toHaveTextContent("Between 1 and 720 hours.");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("keeps sources made of uploaded files to synchronizing by hand", () => {
    wrap(<Sync.Component plan={plan()} source={source({ base_url: null, adapter: "files", upload_ids: [ID] })} canManage />);
    expect(screen.getByRole("radio", { name: "On a schedule" })).toBeDisabled();
    expect(screen.getByText(/upload a newer export/)).toBeInTheDocument();
  });
});

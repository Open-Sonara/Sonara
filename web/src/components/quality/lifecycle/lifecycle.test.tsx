import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { BackupPage, BackupSummary, QualityAsset, QualityBackup, RollbackPreview, TrackAssets } from "@/lib/quality/lifecycle";
import type { QualityJob } from "@/lib/quality/types";
import { BackupManager } from "./backup-manager";
import { TrackAssetsPanel } from "./track-assets";

let permissions = ["quality.use", "quality.manage"];
const api = {
  trackAssets: vi.fn(),
  setPreferred: vi.fn(),
  cancelUpgrade: vi.fn(),
  rollbackPreview: vi.fn(),
  rollback: vi.fn(),
  backups: vi.fn(),
  backupSummary: vi.fn(),
  verifyBackup: vi.fn(),
  deleteBackup: vi.fn(),
  cleanupPreview: vi.fn(),
  cleanupConfirm: vi.fn(),
  job: vi.fn(),
};

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/quality/backups" }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", display_name: "Me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/quality/lifecycle", async (original) => {
  const actual = await original<typeof import("@/lib/quality/lifecycle")>();
  return {
    ...actual,
    lifecycleApi: {
      ...actual.lifecycleApi,
      trackAssets: (...a: unknown[]) => api.trackAssets(...a),
      setPreferred: (...a: unknown[]) => api.setPreferred(...a),
      cancelUpgrade: (...a: unknown[]) => api.cancelUpgrade(...a),
      rollbackPreview: (...a: unknown[]) => api.rollbackPreview(...a),
      rollback: (...a: unknown[]) => api.rollback(...a),
      backups: (...a: unknown[]) => api.backups(...a),
      backupSummary: () => api.backupSummary(),
      verifyBackup: (...a: unknown[]) => api.verifyBackup(...a),
      deleteBackup: (...a: unknown[]) => api.deleteBackup(...a),
      cleanupPreview: (...a: unknown[]) => api.cleanupPreview(...a),
      cleanupConfirm: (...a: unknown[]) => api.cleanupConfirm(...a),
    },
  };
});
vi.mock("@/lib/quality/api", async (original) => {
  const actual = await original<typeof import("@/lib/quality/api")>();
  return { ...actual, qualityJobsApi: { ...actual.qualityJobsApi, get: (id: string) => api.job(id) } };
});

const TRACK = "00000000-0000-7000-8000-000000000001";

function backup(over: Partial<QualityBackup> = {}): QualityBackup {
  return {
    id: "b1", audio_file_id: "old", track_id: TRACK, track_title: "Song", replacement_audio_file_id: "new", location_id: "l1", location_name: "Backup disk", vault_backed: false,
    state: "verified", protection: "protected", protected: true, retain_until: "2027-03-04T00:00:00Z", reason: "upgrade", policy: { retention: "90d", days: 90 },
    size_bytes: 8_000_000, source_sha256: "ab", backup_sha256: "ab", verified_at: "2026-12-04T10:00:00Z", verify_ok: true, same_device: false, original_tier: null,
    original_quality: { codec: "mp3", bitrate_kbps: 320, lossless: false }, created_at: "2026-12-04T10:00:00Z", updated_at: "2026-12-04T10:00:00Z", restored_at: null,
    deleted_at: null, created_by_id: null, job_id: null, reachable: true, ...over,
  };
}

function asset(over: Partial<QualityAsset> = {}): QualityAsset {
  return {
    id: "new", track_id: TRACK, status: "present", status_detail: null, preferred: false, primary: false, superseded_by_id: null, codec: "flac", container: "flac",
    bitrate_kbps: 900, sample_rate_hz: 44100, bit_depth: 16, channels: 2, duration_ms: 200_000, size_bytes: 30_000_000, lossless: true, integrity_status: "ok",
    integrity_level: "full_decode", integrity_checked_at: null, authenticity: null, source: null, summary: {}, library_root: { id: "r1", name: "Music", read_only: false },
    acquired_at: null, created_at: "2026-12-04T10:00:00Z", copies: [], backups: [], ...over,
  };
}

function job(over: Partial<QualityJob> = {}): QualityJob {
  return {
    id: "j1", kind: "upgrade", state: "running", step: "backing_up", waiting_for: null, track_id: TRACK, audio_file_id: null, candidate_id: "c1", created_by_id: null,
    progress: null, params: {}, result: {}, error: null, attempts: 1, next_attempt_at: null, expires_at: null, created_at: "2026-12-04T10:00:00Z", started_at: null,
    finished_at: null, updated_at: "2026-12-04T10:00:00Z", ...over,
  };
}

function assets(over: Partial<TrackAssets> = {}): TrackAssets {
  return {
    track_id: TRACK, preferred_audio_file_id: "new", primary_audio_file_id: "new",
    items: [
      asset({ primary: true, preferred: true }),
      asset({ id: "alt", codec: "aac", lossless: false, bitrate_kbps: 256 }),
      asset({ id: "old", status: "retired", status_detail: "Replaced by a better file.", codec: "mp3", lossless: false, bitrate_kbps: 320, backups: [backup()] }),
    ],
    active_jobs: [],
    ...over,
  };
}

const preview: RollbackPreview = {
  track_id: TRACK, restore_audio_file_id: "old", current_audio_file_id: "new", backup_id: "b1", backup_state: "verified", reachable: true, needs_restore: true,
  already_preferred: false, busy_job_id: null, before: { codec: "flac", lossless: true, bit_depth: 16, sample_rate_hz: 44100 }, after: { codec: "mp3", bitrate_kbps: 320 },
};

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  permissions = ["quality.use", "quality.manage"];
  for (const fn of Object.values(api)) fn.mockReset();
});

describe("a recording's assets", () => {
  it("shows the playing file, other versions and previous files with their backups", async () => {
    api.trackAssets.mockResolvedValue(assets());
    wrap(<TrackAssetsPanel trackId={TRACK} title="Song" />);
    const rows = await screen.findAllByTestId("quality-asset");
    expect(rows).toHaveLength(3);
    expect(within(rows[0]).getByText("FLAC · 16-bit · 44.1 kHz")).toBeInTheDocument();
    expect(within(rows[0]).getByText("Playing now")).toBeInTheDocument();
    expect(within(rows[2]).getByText("Previous file")).toBeInTheDocument();
    expect(within(rows[2]).getByText("Verified")).toBeInTheDocument();
    expect(within(rows[2]).getByText(/Protected until/)).toBeInTheDocument();
    expect(within(rows[0]).queryByRole("button", { name: "Make preferred" })).toBeNull();
    expect(within(rows[1]).getByRole("button", { name: "Make preferred" })).toBeInTheDocument();
    expect(within(rows[0]).getByRole("button", { name: "Let Sonara choose" })).toBeInTheDocument();
  });

  it("changes the preferred file after a confirmation", async () => {
    api.trackAssets.mockResolvedValue(assets());
    api.setPreferred.mockResolvedValue({ track_id: TRACK, preferred_audio_file_id: "alt", primary_audio_file_id: "alt" });
    const user = userEvent.setup();
    wrap(<TrackAssetsPanel trackId={TRACK} title="Song" />);
    const rows = await screen.findAllByTestId("quality-asset");
    await user.click(within(rows[1]).getByRole("button", { name: "Make preferred" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText(/Everyone hears AAC · 256 kbps/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Make preferred" }));
    await waitFor(() => expect(api.setPreferred).toHaveBeenCalledWith(TRACK, "alt"));
  });

  it("restores a previous file from its backup after showing what changes", async () => {
    api.trackAssets.mockResolvedValue(assets());
    api.rollbackPreview.mockResolvedValue(preview);
    api.rollback.mockResolvedValue({ job: job({ kind: "rollback", step: "restoring" }) });
    const user = userEvent.setup();
    wrap(<TrackAssetsPanel trackId={TRACK} title="Song" />);
    const rows = await screen.findAllByTestId("quality-asset");
    await user.click(within(rows[2]).getByRole("button", { name: "Restore this file" }));
    const dialog = await screen.findByTestId("rollback-dialog");
    expect(await within(dialog).findByText("MP3 · 320 kbps")).toBeInTheDocument();
    expect(api.rollbackPreview).toHaveBeenCalledWith(TRACK, { backup_id: "b1", audio_file_id: "old" });
    await user.click(within(dialog).getByRole("button", { name: "Restore previous file" }));
    await waitFor(() => expect(api.rollback).toHaveBeenCalledWith(TRACK, { backup_id: "b1", audio_file_id: "old", retire_current: false }));
    await waitFor(() => expect(screen.queryByTestId("rollback-dialog")).toBeNull());
  });

  it("won't restore from a backup that can't be reached", async () => {
    api.trackAssets.mockResolvedValue(assets());
    api.rollbackPreview.mockResolvedValue({ ...preview, reachable: false });
    const user = userEvent.setup();
    wrap(<TrackAssetsPanel trackId={TRACK} title="Song" />);
    const rows = await screen.findAllByTestId("quality-asset");
    await user.click(within(rows[2]).getByRole("button", { name: "Restore this file" }));
    const dialog = await screen.findByTestId("rollback-dialog");
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/can’t be reached/);
    expect(within(dialog).getByRole("button", { name: "Restore previous file" })).toBeDisabled();
  });

  it("shows an upgrade in progress, locks the actions and can cancel it", async () => {
    api.trackAssets.mockResolvedValue(assets({ active_jobs: [job()] }));
    api.cancelUpgrade.mockResolvedValue(job({ state: "cancelled" }));
    const user = userEvent.setup();
    wrap(<TrackAssetsPanel trackId={TRACK} title="Song" />);
    const progress = await screen.findByTestId("lifecycle-job");
    expect(within(progress).getByText("Backing up the current file")).toBeInTheDocument();
    expect(within(progress).getByRole("progressbar")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Make preferred" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Restore this file" })).toBeNull();
    await user.click(within(progress).getByRole("button", { name: "Cancel upgrade" }));
    await waitFor(() => expect(api.cancelUpgrade).toHaveBeenCalledWith("c1"));
  });

  it("moves a present file to the recycle bin, saying what the recording plays afterwards (Phase 40)", async () => {
    permissions = ["quality.use", "library.manage", "vault.use"];
    api.trackAssets.mockResolvedValue(assets());
    const user = userEvent.setup();
    wrap(<TrackAssetsPanel trackId={TRACK} title="Song" />);
    const rows = await screen.findAllByTestId("quality-asset");
    expect(within(rows[2]).queryByRole("button", { name: "Move to recycle bin" })).toBeNull();
    await user.click(within(rows[1]).getByRole("button", { name: "Move to recycle bin" }));
    const dialog = await screen.findByTestId("vault-trash-dialog");
    expect(within(dialog).getByText("It isn’t the file playing now, so the recording keeps playing as it does.")).toBeInTheDocument();
    expect(within(dialog).getByRole("heading", { name: "Move “Song (AAC · 256 kbps)” to the recycle bin?" })).toBeInTheDocument();
  });

  it("shows a file in the recycle bin as such", async () => {
    api.trackAssets.mockResolvedValue(assets({ items: [asset({ primary: true }), asset({ id: "gone", status: "trashed" })] }));
    wrap(<TrackAssetsPanel trackId={TRACK} title="Song" />);
    const rows = await screen.findAllByTestId("quality-asset");
    expect(within(rows[1]).getByText("In the recycle bin")).toBeInTheDocument();
  });

  it("offers no actions to people who only use quality", async () => {
    permissions = ["quality.use"];
    api.trackAssets.mockResolvedValue(assets());
    wrap(<TrackAssetsPanel trackId={TRACK} title="Song" />);
    await screen.findAllByTestId("quality-asset");
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("the Backup Manager", () => {
  const summary: BackupSummary = { states: { verified: 1, expired: 1 }, used_bytes: 16_000_000, quota_bytes: null, configured: false, maintenance_enabled: false, automatic_cleanup: false, cleanup_confirm_over: 20 };
  const page: BackupPage = { items: [backup(), backup({ id: "b2", track_title: "Other", state: "expired", protected: false, protection: "standard", retain_until: "2026-11-01T00:00:00Z" })], next_cursor: null };

  it("lists backups with their state and retention, and says when no backup location is configured", async () => {
    api.backupSummary.mockResolvedValue(summary);
    api.backups.mockResolvedValue(page);
    wrap(<BackupManager />);
    const rows = await screen.findAllByTestId("backup-row");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByRole("link", { name: "Song" })).toHaveAttribute("href", `/tracks/${TRACK}`);
    expect(within(rows[0]).getByText(/Protected until/)).toBeInTheDocument();
    expect(within(rows[1]).getByText("Expired")).toBeInTheDocument();
    expect(await screen.findByText("No backup location is configured")).toBeInTheDocument();
    expect(screen.getByText("1 verified · 1 expired")).toBeInTheDocument();
  });

  it("checks a backup, and lets only an administrator delete a protected one", async () => {
    api.backupSummary.mockResolvedValue({ ...summary, configured: true });
    api.backups.mockResolvedValue(page);
    api.verifyBackup.mockResolvedValue({ job: job({ kind: "backup_verify" }) });
    api.deleteBackup.mockResolvedValue(undefined);
    const user = userEvent.setup();
    wrap(<BackupManager />);
    const rows = await screen.findAllByTestId("backup-row");
    expect(within(rows[0]).getByRole("button", { name: "Delete" })).toBeDisabled();
    expect(within(rows[0]).getByText(/only an administrator/)).toBeInTheDocument();
    await user.click(within(rows[0]).getByRole("button", { name: "Check now" }));
    await waitFor(() => expect(api.verifyBackup).toHaveBeenCalledWith("b1"));
    await user.click(within(rows[1]).getByRole("button", { name: "Delete" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete backup" }));
    await waitFor(() => expect(api.deleteBackup).toHaveBeenCalledWith("b2"));
  });

  it("says deleting a Vault-backed backup leaves Vault's copy (Phase 40)", async () => {
    api.backupSummary.mockResolvedValue({ ...summary, configured: true });
    api.backups.mockResolvedValue({ items: [backup({ id: "b3", vault_backed: true, location_name: "Offsite", protected: false, protection: "standard" })], next_cursor: null });
    const user = userEvent.setup();
    wrap(<BackupManager />);
    const [row] = await screen.findAllByTestId("backup-row");
    expect(within(row!).getByText(/Held by Sonara Vault on Offsite/)).toBeInTheDocument();
    await user.click(within(row!).getByRole("button", { name: "Delete" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText(/is removed from Quality only: Sonara Vault on Offsite keeps its copy/)).toBeInTheDocument();
  });

  it("previews a cleanup and deletes only after an explicit confirmation", async () => {
    api.backupSummary.mockResolvedValue({ ...summary, configured: true });
    api.backups.mockResolvedValue(page);
    api.cleanupPreview.mockResolvedValue({ job: job({ id: "p1", kind: "backup_cleanup", state: "queued", step: null, candidate_id: null }) });
    api.job.mockResolvedValue(
      job({ id: "p1", kind: "backup_cleanup", state: "ready", step: null, candidate_id: null, result: { backup_ids: ["b2"], count: 1, bytes: 8_000_000, kept: [{ backup_id: "b1", reasons: ["protected"] }], kept_count: 1, large: false, confirm_over: 20, filters: {} } }),
    );
    api.cleanupConfirm.mockResolvedValue({ job: job({ id: "p2", kind: "backup_cleanup", state: "queued" }) });
    const user = userEvent.setup();
    wrap(<BackupManager />);
    await screen.findAllByTestId("backup-row");
    await user.click(screen.getByRole("button", { name: "Clean up backups" }));
    const dialog = await screen.findByTestId("backup-cleanup");
    await user.click(within(dialog).getByRole("button", { name: "Preview the cleanup" }));
    expect(api.cleanupPreview).toHaveBeenCalledWith({ expired_only: true, include_failed: true });
    const plan = await within(dialog).findByTestId("backup-cleanup-preview");
    expect(within(plan).getByText(/1 backup can be deleted/)).toBeInTheDocument();
    expect(within(plan).getByText("Protected within its retention: 1")).toBeInTheDocument();
    const confirm = within(dialog).getByRole("button", { name: "Delete backups" });
    expect(confirm).toBeDisabled();
    await user.click(within(dialog).getByRole("checkbox", { name: /Delete 1 backup/ }));
    await user.click(confirm);
    await waitFor(() => expect(api.cleanupConfirm).toHaveBeenCalledWith("p1", false));
    await waitFor(() => expect(screen.queryByTestId("backup-cleanup")).toBeNull());
  });

  it("hides the actions from people who only use quality", async () => {
    permissions = ["quality.use"];
    api.backupSummary.mockResolvedValue(summary);
    api.backups.mockResolvedValue(page);
    wrap(<BackupManager />);
    await screen.findAllByTestId("backup-row");
    expect(screen.queryByRole("button", { name: "Clean up backups" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Check now" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
  });
});

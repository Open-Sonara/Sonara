import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Profile } from "@/components/quality/track/profile";
import { blankRule, type ProfileList, type QualityProfile, type QualityProfileSettings, type QualitySettings, type Tier, type TrackQuality } from "@/lib/quality/profiles";
import { MASTERING_HINTS, monitoringPolicyHint } from "./profile-editor";
import { QualityProfiles } from "./quality-profiles";
import { QualitySettingsPage } from "./quality-settings";
import { TierEditor } from "./tier-editor";

let permissions = ["quality.use"];
const list = vi.fn();
const create = vi.fn();
const assignments = vi.fn();
const track = vi.fn();
const acceptFallback = vi.fn();
const approveFallback = vi.fn();
const getSettings = vi.fn();
const putSettings = vi.fn();

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions }, features: null }) }));
vi.mock("@/lib/quality/profiles", async (original) => {
  const actual = await original<typeof import("@/lib/quality/profiles")>();
  return {
    ...actual,
    qualityProfilesApi: {
      ...actual.qualityProfilesApi,
      list: () => list(),
      create: (body: unknown) => create(body),
      assignments: () => assignments(),
      track: (id: string) => track(id),
      acceptFallback: (id: string, permanent: boolean) => acceptFallback(id, permanent),
      approveFallback: (id: string) => approveFallback(id),
    },
    qualitySettingsApi: { get: () => getSettings(), put: (body: unknown) => putSettings(body) },
  };
});

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const TRACK = "0193a2b4-0000-7000-8000-0000000000a1";

function tier(key: string, label: string, kind: Tier["kind"], codecs: string[] = []): Tier {
  return { key, label, kind, rules: [{ ...blankRule(), codecs }] };
}

function settings(tiers: Tier[]): QualityProfileSettings {
  return {
    tiers,
    fallback: { mode: "temporary", minimum_tier: null },
    monitoring: { enabled: false, policy: "until_preferred", target_tier: null, max_attempts: null },
    improvement: { min_tier_steps: 1, bitrate_step_pct: 50, integrity: true, compatibility: true, require_approval: false },
    mastering: { preference: "keep_current", cross_mastering: "ask" },
    integrity_min: "not_failed",
    authenticity_min: "not_suspected",
    replacement: null,
    retention: { policy: null, days: null, keep_versions: null, protection: null },
  };
}

const LADDER = [tier("lossless", "Lossless", "preferred", ["flac"]), tier("high", "High", "acceptable", ["opus"]), tier("low", "Low", "temporary", ["mp3"])];

function profile(over: Partial<QualityProfile> = {}): QualityProfile {
  return {
    id: "p-official",
    name: "Lossless Preferred",
    description: "Lossless first.",
    scope: "system",
    origin: "official",
    official_key: "lossless_preferred",
    official: true,
    needs_review: false,
    reviewed_at: null,
    editable: false,
    version: 1,
    owner_id: null,
    settings: settings(LADDER),
    used_by: 0,
    relies_on: [],
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    ...over,
  };
}

function profileList(items: QualityProfile[], canManage = false): ProfileList {
  return {
    items,
    personal_profile_id: null,
    default_settings: settings(LADDER),
    options: {
      codecs: [
        { key: "flac", label: "FLAC", lossless: true, guideline_kbps: null },
        { key: "opus", label: "Opus", lossless: false, guideline_kbps: 128 },
        { key: "mp3", label: "MP3", lossless: false, guideline_kbps: 256 },
      ],
      tier_kinds: ["preferred", "acceptable", "temporary", "emergency", "rejected"],
      fallback_modes: ["strict", "acceptable", "temporary", "ask", "best_available", "existing_only"],
      monitoring_policies: ["until_preferred", "stop_on_acceptable", "preferred_mastering", "significant_only", "never"],
      integrity_minimums: ["any", "not_failed", "verified", "decoded"],
      authenticity_minimums: ["any", "not_suspected", "no_indicators"],
      mastering_preferences: ["keep_current", "original", "remastered", "any"],
      replacements: ["keep_both", "replace_with_backup", "replace_after_retention", "manual_cleanup", "never_replace", "replace_without_backup"],
      retentions: ["7d", "30d", "90d", "1y", "indefinite", "keep_latest", "keep_versions", "preserve_originals", "custom"],
      can_manage: canManage,
      replace_without_backup_allowed: false,
      max_tiers: 12,
      max_rules: 8,
    },
  };
}

beforeEach(() => {
  permissions = ["quality.use"];
  list.mockReset();
  create.mockReset();
  assignments.mockReset().mockResolvedValue({ items: [] });
  track.mockReset();
  acceptFallback.mockReset();
  approveFallback.mockReset();
  getSettings.mockReset();
  putSettings.mockReset();
});

describe("Quality profiles", () => {
  it("lists officials read-only with Copy, and your own profiles editable", async () => {
    list.mockResolvedValue(profileList([profile(), profile({ id: "p-mine", name: "My ladder", scope: "personal", official: false, official_key: null, origin: "user", editable: true, owner_id: "me" })]));
    wrap(<QualityProfiles />);
    const official = await screen.findByRole("region", { name: "Official" });
    expect(within(official).getByText("Lossless Preferred")).toBeInTheDocument();
    expect(within(official).getByRole("button", { name: "View Lossless Preferred" })).toBeInTheDocument();
    expect(within(official).getByRole("button", { name: "Copy Lossless Preferred" })).toBeInTheDocument();
    expect(within(official).queryByRole("button", { name: /Delete/ })).not.toBeInTheDocument();
    expect(within(official).getByText(/Lossless → High → Low · Temporary fallbacks/)).toBeInTheDocument();
    const mine = screen.getByRole("region", { name: "Yours" });
    expect(within(mine).getByRole("button", { name: "Edit My ladder" })).toBeInTheDocument();
    expect(within(mine).getByRole("button", { name: "Delete My ladder" })).toBeInTheDocument();
    // without quality.manage, assignments can't be changed
    expect(await screen.findByText("No other assignments.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Assign" })).not.toBeInTheDocument();
  });

  it("says when an official relies on settings that are off", async () => {
    list.mockResolvedValue(profileList([profile({ name: "Data Saver", official_key: "data_saver", relies_on: [{ key: "storage_streaming.variants_enabled", label: "Streaming variants", on: false }] })]));
    wrap(<QualityProfiles />);
    expect(await screen.findByText(/Relies on settings that are off/)).toBeInTheDocument();
    expect(screen.getByText(/Streaming variants\. It classifies files without them/)).toBeInTheDocument();
  });

  it("opens an official read-only, and creates a new profile from the defaults", async () => {
    const user = userEvent.setup();
    list.mockResolvedValue(profileList([profile()]));
    create.mockImplementation((body: { name: string }) => Promise.resolve(profile({ id: "p-new", name: body.name, editable: true, official: false, official_key: null })));
    wrap(<QualityProfiles />);
    await user.click(await screen.findByRole("button", { name: "View Lossless Preferred" }));
    let dialog = await screen.findByTestId("quality-profile-dialog");
    expect(within(dialog).getByText(/copy it to make your own version/)).toBeInTheDocument();
    expect(within(dialog).getByTestId("quality-profile-name")).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "Copy to edit" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("quality-profile-dialog")).not.toBeInTheDocument());

    await user.click(screen.getByTestId("quality-profile-new"));
    dialog = await screen.findByTestId("quality-profile-dialog");
    await user.click(within(dialog).getByTestId("quality-profile-save"));
    expect(await within(dialog).findByText("Enter a name.")).toBeInTheDocument();
    expect(create).not.toHaveBeenCalled();
    await user.type(within(dialog).getByTestId("quality-profile-name"), "Mine");
    await user.click(within(dialog).getByTestId("quality-profile-save"));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    const body = create.mock.calls[0][0] as { name: string; scope: string; settings: QualityProfileSettings };
    expect(body.name).toBe("Mine");
    expect(body.scope).toBe("personal");
    expect(body.settings.tiers.map((t) => t.key)).toEqual(["lossless", "high", "low"]);
  });
});

describe("monitoring and mastering in the editor", () => {
  it("says what each setting does, and what Sonara can't tell apart", async () => {
    const user = userEvent.setup();
    permissions = ["quality.use", "quality.manage"];
    const house = profile({
      id: "p-house",
      name: "House",
      origin: "user",
      official: false,
      official_key: null,
      editable: true,
      settings: { ...settings(LADDER), monitoring: { enabled: true, policy: "preferred_mastering", target_tier: null, max_attempts: null }, mastering: { preference: "original", cross_mastering: "ask" } },
    });
    const mine = profile({ id: "p-mine", name: "Mine", scope: "personal", origin: "user", official: false, official_key: null, editable: true, owner_id: "me" });
    list.mockResolvedValue(profileList([house, mine], true));
    wrap(<QualityProfiles />);
    await user.click(await screen.findByRole("button", { name: "Edit House" }));
    let dialog = await screen.findByTestId("quality-profile-dialog");
    expect(within(dialog).getByText(/join the quality watchlist: searched within the server’s daily budget and offered, never downloaded unless automatic upgrades are allowed/)).toBeInTheDocument();
    expect(within(dialog).getByText(/when it can’t tell, it stops at the desired tier/)).toBeInTheDocument();
    expect(within(dialog).getByText(/a candidate without a marker may be either/)).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("quality-profile-dialog")).not.toBeInTheDocument());
    // a personal profile never puts recordings on the shared watchlist, and says so
    await user.click(screen.getByRole("button", { name: "Edit Mine" }));
    dialog = await screen.findByTestId("quality-profile-dialog");
    expect(within(dialog).getByText(/it never puts recordings on the shared quality watchlist/)).toBeInTheDocument();
  });

  it("names each policy's stopping rule and the tier steps a significant improvement needs", () => {
    expect(monitoringPolicyHint("until_preferred", 1)).toBe("Searches until a recording reaches the desired tier.");
    expect(monitoringPolicyHint("stop_on_acceptable", 1)).toMatch(/acceptable or preferred tier/);
    expect(monitoringPolicyHint("significant_only", 1)).toMatch(/at least one tier better/);
    expect(monitoringPolicyHint("significant_only", 2)).toMatch(/at least 2 tiers better/);
    expect(monitoringPolicyHint("never", 1)).toMatch(/not even temporary fallbacks\. A person can still ask/);
    expect(MASTERING_HINTS.any).toMatch(/still waits for a person/);
    expect(MASTERING_HINTS.keep_current).toMatch(/current \(or pinned\) mastering/);
  });
});

function Harness({ onChange }: { onChange: (s: QualityProfileSettings) => void }) {
  const [value, setValue] = useState(settings(LADDER));
  return (
    <TierEditor
      settings={value}
      onChange={(next) => {
        setValue(next);
        onChange(next);
      }}
      codecs={profileList([]).options.codecs}
      errors={{}}
    />
  );
}

describe("the tier editor", () => {
  it("reorders tiers by keyboard on the handle and with the move buttons", async () => {
    const user = userEvent.setup();
    const changed = vi.fn();
    render(<Harness onChange={changed} />);
    const labels = () => screen.getAllByTestId("tier-card").map((c) => c.getAttribute("aria-label"));
    expect(labels()).toEqual(["1. Lossless", "2. High", "3. Low"]);
    screen.getByRole("button", { name: /Reorder Low, position 3 of 3/ }).focus();
    await user.keyboard("{ArrowUp}");
    expect(labels()).toEqual(["1. Lossless", "2. Low", "3. High"]);
    expect(screen.getByRole("status")).toHaveTextContent("Low moved to position 2 of 3.");
    await user.keyboard("{Home}");
    expect(labels()).toEqual(["1. Low", "2. Lossless", "3. High"]);
    await user.click(screen.getByRole("button", { name: "Move Low down" }));
    expect(labels()).toEqual(["1. Lossless", "2. Low", "3. High"]);
    expect(screen.getByRole("button", { name: "Move Lossless up" })).toBeDisabled();
  });

  it("adds and removes tiers, keeping the minimum and desired tier in step", async () => {
    const user = userEvent.setup();
    const changed = vi.fn();
    render(<Harness onChange={changed} />);
    await user.click(screen.getByTestId("tier-add"));
    expect(screen.getAllByTestId("tier-card")).toHaveLength(4);
    const last = changed.mock.calls.at(-1)?.[0] as QualityProfileSettings;
    expect(last.tiers[3]).toMatchObject({ key: "tier-4", label: "Tier 4", kind: "acceptable" });
    await user.click(screen.getByRole("button", { name: "Remove Tier 4" }));
    expect(screen.getAllByTestId("tier-card")).toHaveLength(3);
  });

  it("follows the label with the key until the key is edited", async () => {
    const user = userEvent.setup();
    const changed = vi.fn();
    render(<Harness onChange={changed} />);
    const names = screen.getAllByTestId("tier-label");
    await user.clear(names[2]);
    await user.type(names[2], "Emergency MP3");
    const last = changed.mock.calls.at(-1)?.[0] as QualityProfileSettings;
    expect(last.tiers[2]).toMatchObject({ label: "Emergency MP3", key: "emergency-mp3" });
  });
});

function qualitySettings(over: Partial<QualitySettings> = {}): QualitySettings {
  return {
    probe_on_import: true, analysis_scan_enabled: false, verification_scan_enabled: false, analyze_non_primary: true, window_start: "01:00", window_end: "06:00",
    timezone: "UTC", max_concurrency: 1, max_minutes_per_run: 60, max_files_per_run: 500, max_temp_gb: 5, low_priority: true,
    verification: { acquisition: "container", upgrade_candidate: "full_decode", library_scan: "partial_decode", restore: "full_decode" },
    spectrogram_cache_mb: 512, monitoring_enabled: false, searches_per_run: 20, searches_per_day: 200, search_backoff_hours: 24, max_backoff_days: 30,
    max_search_attempts: 10, auto_upgrade_enabled: false, inbox_candidates_to_review: false, replacement_default: "replace_with_backup", replace_without_backup_allowed: false,
    backup_maintenance_enabled: false, backup_retention: "90d", backup_retention_days: 90, backup_keep_versions: 1, backup_protection: "protected", backup_quota_gb: 0,
    backup_verify_interval_days: 30, backup_expiring_notice_days: 7, automatic_cleanup: false, cleanup_confirm_over: 20, alternate_asset_fallback: true,
    digest_frequency: "off", notification_min_severity: "info", history_days: 0, ...over,
  };
}

describe("Quality settings", () => {
  it("is for administrators only", () => {
    wrap(<QualitySettingsPage />);
    expect(screen.getByText("Administrators only")).toBeInTheDocument();
    expect(getSettings).not.toHaveBeenCalled();
  });

  it("explains destructive settings and asks before turning one on", async () => {
    const user = userEvent.setup();
    permissions = ["quality.use", "system.manage"];
    getSettings.mockResolvedValue(qualitySettings());
    putSettings.mockImplementation((body: QualitySettings) => Promise.resolve(body));
    wrap(<QualitySettingsPage />);
    expect(await screen.findByText(/Expired backups will be deleted without asking/)).toBeInTheDocument();
    expect(screen.getByText(/A replaced file can’t be restored/)).toBeInTheDocument();
    await user.click(screen.getByTestId("quality-setting-automatic_cleanup"));
    await user.click(screen.getByTestId("quality-settings-save"));
    const confirm = await screen.findByRole("alertdialog");
    expect(within(confirm).getByText("Let Sonara act on its own?")).toBeInTheDocument();
    expect(within(confirm).getByText(/Delete expired backups automatically:/)).toBeInTheDocument();
    expect(putSettings).not.toHaveBeenCalled();
    await user.click(within(confirm).getByRole("button", { name: "Turn on and save" }));
    await waitFor(() => expect(putSettings).toHaveBeenCalledTimes(1));
    expect((putSettings.mock.calls[0][0] as QualitySettings).automatic_cleanup).toBe(true);
  });

  it("refuses an inconsistent window before saving", async () => {
    const user = userEvent.setup();
    permissions = ["quality.use", "system.manage"];
    getSettings.mockResolvedValue(qualitySettings());
    wrap(<QualitySettingsPage />);
    const end = await screen.findByTestId("quality-setting-window_end");
    await user.clear(end);
    await user.click(screen.getByTestId("quality-settings-save"));
    expect(await screen.findByText("Set both the start and the end, or neither.")).toBeInTheDocument();
    expect(putSettings).not.toHaveBeenCalled();
  });
});

function trackQuality(over: Partial<TrackQuality> = {}): TrackQuality {
  return {
    track_id: TRACK,
    profile: { id: "p1", name: "Lossless Preferred", version: 1, source: "artist", shared: true, limited: [], official_key: "lossless_preferred", scope: "system" },
    status: {
      assessed_audio_file_id: "f1",
      assessed_file: null,
      compliance: "temporary",
      temporary: true,
      accepted_permanently: false,
      accepted_at: null,
      accepted_by_id: null,
      monitoring: "none",
      upgrade_available: false,
      pinned_mastering: null,
      assessed_at: "2026-12-01T10:00:00Z",
      dirty: false,
    },
    tier: { key: "low", label: "Low", kind: "temporary", rank: 2 },
    desired: { key: "lossless", label: "Lossless", kind: "preferred", rank: 0 },
    compliance: "temporary",
    assessable: true,
    reasons: ["MP3 at 192 kbps matches “Low” (claimed by the file)."],
    dimensions: [{ key: "encoding", state: "warning", provenance: "claimed", reasons: ["MP3 192 kbps."], codes: ["tier_temporary"] }],
    fallback_mode: "ask",
    needs_approval: true,
    approval: null,
    personal: null,
    actions: { accept: false, undo_accept: false, approve: false, assign: false },
    ...over,
  };
}

describe("the recording's quality profile part", () => {
  it("shows the profile and where it comes from, the tiers and compliance with reasons", async () => {
    track.mockResolvedValue(trackQuality());
    const { Component } = Profile;
    expect(Profile.available).toBe(true);
    wrap(<Component trackId={TRACK} title="Song" />);
    expect(await screen.findByText("“Lossless Preferred”, from its artist.")).toBeInTheDocument();
    expect(screen.getByText("Temporary fallback", { selector: "span" })).toBeInTheDocument();
    expect(screen.getByText("Low (temporary fallback)")).toBeInTheDocument();
    expect(screen.getByText("Lossless (preferred)")).toBeInTheDocument();
    expect(screen.getByText("Waiting for approval")).toBeInTheDocument();
    expect(screen.getByText(/matches “Low”/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Accept permanently" })).not.toBeInTheDocument();
  });

  it("lets a quality manager approve and accept a fallback", async () => {
    const user = userEvent.setup();
    const approved = trackQuality({ needs_approval: false, approval: { at: "2026-12-02T10:00:00Z", by_id: "me" }, actions: { accept: true, undo_accept: false, approve: false, assign: false } });
    const accepted = trackQuality({ status: { ...trackQuality().status, accepted_permanently: true }, actions: { accept: false, undo_accept: true, approve: false, assign: false } });
    let current = trackQuality({ actions: { accept: true, undo_accept: false, approve: true, assign: false } });
    track.mockImplementation(() => Promise.resolve(current));
    approveFallback.mockImplementation(() => Promise.resolve((current = approved)));
    acceptFallback.mockImplementation(() => Promise.resolve((current = accepted)));
    const { Component } = Profile;
    wrap(<Component trackId={TRACK} title="Song" />);
    await user.click(await screen.findByTestId("track-quality-approve"));
    await waitFor(() => expect(approveFallback).toHaveBeenCalledWith(TRACK));
    expect(await screen.findByText("Fallback approved")).toBeInTheDocument();
    await user.click(screen.getByTestId("track-quality-accept"));
    const confirm = await screen.findByRole("alertdialog");
    expect(within(confirm).getByText(/stops looking for upgrades/)).toBeInTheDocument();
    await user.click(within(confirm).getByRole("button", { name: "Accept permanently" }));
    await waitFor(() => expect(acceptFallback).toHaveBeenCalledWith(TRACK, true));
    expect(await screen.findByRole("button", { name: "Undo permanent acceptance" })).toBeInTheDocument();
  });

  it("says plainly when no profile applies", async () => {
    track.mockResolvedValue(trackQuality({ profile: null, compliance: "no_profile", tier: null, desired: null, reasons: [], dimensions: [], fallback_mode: null, needs_approval: false }));
    const { Component } = Profile;
    wrap(<Component trackId={TRACK} title="Song" />);
    expect(await screen.findByText("No quality profile applies to this recording.")).toBeInTheDocument();
  });
});

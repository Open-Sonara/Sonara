import { describe, expect, it } from "vitest";
import type { RecognitionCandidate, RecognitionSummary } from "@/lib/api/types";
import {
  RECOGNITION_TABS,
  approveResultText,
  skippedTitles,
  attemptText,
  canDecide,
  candidateDetails,
  candidateLinkLabel,
  candidateMethodLabel,
  candidateSources,
  moduleNamesFromServices,
  songLinkLabel,
  paidServiceState,
  paidUsageText,
  recognitionServiceName,
  parseRecognitionTab,
  queueResultText,
  recognitionNotices,
  recognitionReasonLabel,
  recognitionStatusLabel,
  scorePercent,
  sortedCandidates,
  tabCount,
} from "./recognition";
import { fractionToPercent, percentToFraction, validateDuplicateSettings, validateRecognitionSettings } from "./recognition-settings";

const candidate = (over: Partial<RecognitionCandidate> = {}): RecognitionCandidate => ({
  key: "rec:1",
  provider: "local",
  providers: ["local"],
  score: 0.9,
  method: "fingerprint",
  recording_id: null,
  track_id: null,
  title: "Song",
  artist: "Artist",
  album: "Album",
  duration_s: 221,
  ...over,
});

const summary = (over: Partial<RecognitionSummary> = {}): RecognitionSummary => ({
  unidentified: 3,
  jobs: { queued: 1, matched: 2, review: 4, no_match: 0, failed: 1, applied: 7, rejected: 0 },
  needs_review: 6,
  potential_duplicates: 2,
  fingerprints: { total: 10, identified: 4, orphaned: 1 },
  enabled: true,
  fpcalc_available: true,
  acoustid_configured: true,
  services: [
    { id: "audd", name: "AudD", configured: false, enabled: false },
    { id: "acrcloud", name: "ACRCloud", configured: false, enabled: false },
  ],
  paid_used_today: 0,
  paid_daily_limit: 100,
  microphone: { available: false, reason: "No recognition service that can identify a recording is set up.", services: [] },
  problem: null,
  ...over,
});

describe("recognition wording", () => {
  it("labels reasons and statuses in plain words", () => {
    expect(recognitionReasonLabel("untagged")).toBe("No tags");
    expect(recognitionReasonLabel("generic_title")).toBe("Placeholder title");
    expect(recognitionReasonLabel("unknown_artist")).toBe("No artist");
    expect(recognitionReasonLabel("requested")).toBe("Requested");
    expect(recognitionReasonLabel("brand_new")).toBe("brand new");
    expect(recognitionStatusLabel("applied")).toBe("Identified");
    expect(recognitionStatusLabel("review")).toBe("Low confidence");
    expect(recognitionStatusLabel("no_match")).toBe("Not found");
  });

  it("shows scores as whole percentages", () => {
    expect(scorePercent(0.934)).toBe("93%");
    expect(scorePercent(1)).toBe("100%");
    expect(scorePercent(1.2)).toBe("100%");
    expect(scorePercent(null)).toBe("—");
  });

  it("names where a candidate came from", () => {
    expect(candidateSources(candidate({ track_id: "t1" }))).toEqual(["Your library"]);
    expect(candidateSources(candidate())).toEqual(["Fingerprint database"]);
    expect(candidateSources(candidate({ provider: "acoustid", providers: ["acoustid", "local"] }))).toEqual(["AcoustID", "Fingerprint database"]);
    expect(candidateSources(candidate({ providers: [] }))).toEqual(["Fingerprint database"]);
    expect(candidateMethodLabel(candidate({ method: "checksum" }))).toBe("identical file");
    expect(candidateMethodLabel(candidate())).toBeNull();
    expect(candidateDetails(candidate())).toBe("Artist · Album · 3:41");
    expect(candidateDetails(candidate({ artist: null, album: null, duration_s: null }))).toBe("");
  });

  it("orders candidates best first", () => {
    const list = [candidate({ key: "a", score: 0.6 }), candidate({ key: "b", score: 0.95 }), candidate({ key: "c", score: 0.8 })];
    expect(sortedCandidates(list).map((c) => c.key)).toEqual(["b", "c", "a"]);
    expect(list[0].key).toBe("a");
  });

  it("lets only undecided jobs with a suggestion be applied", () => {
    expect(canDecide({ status: "review", candidates: [candidate()] })).toBe(true);
    expect(canDecide({ status: "matched", candidates: [candidate()] })).toBe(true);
    expect(canDecide({ status: "review", candidates: [] })).toBe(false);
    expect(canDecide({ status: "applied", candidates: [candidate()] })).toBe(false);
    expect(canDecide({ status: "no_match", candidates: [] })).toBe(false);
  });

  it("describes attempts and the next try", () => {
    const now = new Date("2026-11-28T12:00:00Z");
    expect(attemptText({ attempts: 0, next_attempt_at: null, status: "queued" }, now)).toBeNull();
    expect(attemptText({ attempts: 1, next_attempt_at: null, status: "failed" }, now)).toBe("1 attempt");
    expect(attemptText({ attempts: 2, next_attempt_at: "2026-12-01T12:00:00Z", status: "failed" }, now)).toBe("2 attempts · next try in 3 days");
    expect(attemptText({ attempts: 3, next_attempt_at: "2026-11-28T11:00:00Z", status: "failed" }, now)).toBe("3 attempts · next try at the next run");
    expect(attemptText({ attempts: 0, next_attempt_at: "2026-12-01T12:00:00Z", status: "applied" }, now)).toBeNull();
  });

  it("reports queue and approval results honestly", () => {
    expect(queueResultText(0)).toMatch(/^Nothing to recognize/);
    expect(queueResultText(1)).toMatch(/^Queued 1 track\./);
    expect(queueResultText(1200)).toMatch(/^Queued 1,200 tracks\./);
    expect(approveResultText({ applied: 3, skipped: 0 })).toBe("Applied the best match to 3 tracks.");
    expect(approveResultText({ applied: 1, skipped: 2 })).toBe("Applied the best match to 1 track; 2 skipped (already decided or nothing to apply).");
  });
});

describe("recognition tabs", () => {
  it("defaults to Needs review and ignores unknown tabs", () => {
    expect(RECOGNITION_TABS[0].value).toBe("needs_review");
    expect(RECOGNITION_TABS.map((t) => t.label)).toEqual(["Needs review", "Identified", "Not found", "Failed", "Rejected", "Queued"]);
    expect(parseRecognitionTab("failed")).toBe("failed");
    expect(parseRecognitionTab("matched")).toBe("needs_review");
    expect(parseRecognitionTab(null)).toBe("needs_review");
  });

  it("counts each tab from the summary", () => {
    const s = summary();
    expect(tabCount(s, "needs_review")).toBe(6);
    expect(tabCount(s, "applied")).toBe(7);
    expect(tabCount(s, "rejected")).toBe(0);
    expect(tabCount({ jobs: {}, needs_review: 0 }, "queued")).toBe(0);
    expect(tabCount(undefined, "queued")).toBeUndefined();
  });
});

describe("recognition notices", () => {
  it("says nothing when everything works", () => {
    expect(recognitionNotices(summary())).toEqual([]);
  });

  it("explains a missing fpcalc, a provider problem and a missing AcoustID key", () => {
    const notices = recognitionNotices(summary({ fpcalc_available: false, acoustid_configured: false, problem: "AcoustID rejected the API key." }));
    expect(notices.map((n) => [n.id, n.tone])).toEqual([
      ["fpcalc", "error"],
      ["problem", "error"],
      ["acoustid", "info"],
    ]);
    expect(notices[1].body).toBe("AcoustID rejected the API key.");
    expect(notices[2].body).toContain("an administrator adds an AcoustID application key in Settings → Integrations → API keys");
    expect(notices[2].body).not.toContain("SONARA_");
    expect(notices[2].body).toMatch(/free for non-commercial use and never required/);
  });

  it("says when recognition is turned off", () => {
    const notices = recognitionNotices(summary({ enabled: false }));
    expect(notices.map((n) => n.id)).toEqual(["disabled"]);
  });

  it("names skipped tracks that are on screen", () => {
    const jobs = ["A", "B", "C", "D", "E"].map((t, i) => ({ id: String(i), track: { title: t } as never }));
    expect(skippedTitles([], jobs)).toBeNull();
    expect(skippedTitles(["9"], jobs)).toBeNull();
    expect(skippedTitles(["0"], jobs)).toBe("“A”");
    expect(skippedTitles(["0", "1"], jobs)).toBe("“A” and “B”");
    expect(skippedTitles(["0", "1", "2", "3", "4"], jobs)).toBe("“A”, “B”, “C” and 2 more");
  });
});

describe("recognition and duplicate settings", () => {
  it("converts scores to whole percentages and back", () => {
    expect(fractionToPercent(0.97)).toBe(97);
    expect(fractionToPercent(0.905)).toBe(91);
    expect(percentToFraction(97)).toBe(0.97);
    expect(Number.isNaN(percentToFraction(Number.NaN))).toBe(true);
  });

  it("checks the ranges the server accepts", () => {
    const rec = { enabled: true, auto_queue: true, acoustid: true, audd: true, acrcloud: true, paid_daily_limit: 100, microphone: true, auto_apply: true };
    expect(validateRecognitionSettings({ ...rec, auto_apply_score: 0.9 })).toEqual({});
    expect(validateRecognitionSettings({ ...rec, auto_apply_score: 0.9, paid_daily_limit: 0 })).toEqual({});
    expect(validateRecognitionSettings({ ...rec, auto_apply_score: 0.9, paid_daily_limit: 100_000 })).toEqual({});
    expect(validateRecognitionSettings({ ...rec, auto_apply_score: 0.9, paid_daily_limit: 100_001 })).toHaveProperty("paid_daily_limit");
    expect(validateRecognitionSettings({ ...rec, auto_apply_score: 0.9, paid_daily_limit: -1 })).toHaveProperty("paid_daily_limit");
    expect(validateRecognitionSettings({ ...rec, auto_apply_score: 0.9, paid_daily_limit: 2.5 })).toHaveProperty("paid_daily_limit");
    expect(validateRecognitionSettings({ ...rec, auto_apply_score: 0.9, paid_daily_limit: Number.NaN })).toHaveProperty("paid_daily_limit");
    expect(validateRecognitionSettings({ ...rec, auto_apply_score: 0.5 })).toEqual({});
    expect(validateRecognitionSettings({ ...rec, auto_apply_score: 0.49 })).toHaveProperty("auto_apply_score");
    expect(validateRecognitionSettings({ ...rec, auto_apply_score: Number.NaN })).toHaveProperty("auto_apply_score");
    expect(validateDuplicateSettings({ action: "ask", show_related: true, move_files: false, backup_folder: null, min_confidence: 0.97 })).toEqual({});
    expect(validateDuplicateSettings({ action: "ask", show_related: true, move_files: false, backup_folder: null, min_confidence: 0.89 })).toHaveProperty("min_confidence");
    expect(validateDuplicateSettings({ action: "ask", show_related: true, move_files: false, backup_folder: null, min_confidence: 1.01 })).toHaveProperty("min_confidence");
  });
});

describe("paid recognition services", () => {
  it("names every recognition service, including modules", () => {
    expect(recognitionServiceName("audd")).toBe("AudD");
    expect(recognitionServiceName("acrcloud")).toBe("ACRCloud");
    expect(recognitionServiceName("acoustid")).toBe("AcoustID");
    expect(recognitionServiceName("module:shazam-bridge")).toBe("Module: shazam-bridge");
    expect(recognitionServiceName("other")).toBe("other");
    expect(candidateSources(candidate({ provider: "audd", providers: ["audd"] }))).toEqual(["AudD"]);
    expect(candidateSources(candidate({ provider: "acrcloud", providers: ["acrcloud", "local"], track_id: "t1" }))).toEqual(["ACRCloud", "Your library"]);
    expect(candidateSources(candidate({ provider: "module:x", providers: [] }))).toEqual(["Module: x"]);
  });

  it("labels the song's page by where it goes, https only", () => {
    expect(candidateLinkLabel(candidate({ provider: "audd", providers: ["audd"], link: "https://lis.tn/abc" }))).toBe("Open on AudD");
    expect(candidateLinkLabel(candidate({ provider: "audd", providers: ["audd"], link: "http://lis.tn/abc" }))).toBeNull();
    expect(candidateLinkLabel(candidate({ provider: "audd", providers: ["audd"], link: null }))).toBeNull();
    expect(candidateLinkLabel(candidate({ provider: "module:shazam", providers: ["module:shazam"], link: "https://www.shazam.com/track/123/song" }))).toBe("Open on Shazam");
    expect(songLinkLabel("https://example.com/x")).toBe("Open the song’s page");
    expect(songLinkLabel("https://audd.io/x")).toBe("Open on AudD");
    expect(songLinkLabel("https://open.spotify.com/track/1")).toBe("Open on Spotify");
    expect(songLinkLabel("javascript:alert(1)")).toBeNull();
    expect(songLinkLabel("not a link")).toBeNull();
  });

  it("names recognition modules when their names are known", () => {
    expect(recognitionServiceName("module:shazam", { shazam: "Shazam" })).toBe("Shazam");
    expect(recognitionServiceName("module:other", { shazam: "Shazam" })).toBe("Module: other");
    expect(candidateSources(candidate({ provider: "module:shazam", providers: ["module:shazam", "audd"] }), { shazam: "Shazam" })).toEqual(["Shazam", "AudD"]);
    // Listeners only get names: one module among the services and one module answering is unambiguous.
    expect(moduleNamesFromServices(["Shazam", "AudD"], ["module:shazam", "audd"])).toEqual({ shazam: "Shazam" });
    expect(moduleNamesFromServices(["Shazam", "Other", "AudD"], ["module:shazam"])).toEqual({});
    expect(moduleNamesFromServices(["Shazam"], ["module:a", "module:b"])).toEqual({});
    expect(moduleNamesFromServices(["AudD", "ACRCloud"], ["audd"])).toEqual({});
  });

  it("says whether each paid service is set up and on", () => {
    expect(paidServiceState({ id: "audd", configured: false, enabled: false })).toEqual({ tone: "neutral", text: "Not set up: needs an API token (Settings → Integrations → API keys)" });
    expect(paidServiceState({ id: "acrcloud", configured: false, enabled: false }).text).toBe(
      "Not set up: needs a host, an access key and an access secret (Settings → Integrations → API keys)",
    );
    expect(paidServiceState({ id: "audd", configured: true, enabled: true })).toEqual({ tone: "good", text: "On" });
    expect(paidServiceState({ id: "audd", configured: true, enabled: false })).toEqual({ tone: "warning", text: "Off in settings" });
    expect(paidServiceState({ id: "mystery", configured: false, enabled: false }).text).toBe("Not set up");
  });

  it("counts today's paid requests against the limit", () => {
    expect(paidUsageText(3, 100)).toBe("3 of 100 paid requests used today");
    expect(paidUsageText(1200, 100000)).toBe("1,200 of 100,000 paid requests used today");
    expect(paidUsageText(0, 0)).toBe("Paid requests are off (daily limit 0).");
    expect(paidUsageText(4, 0)).toBe("Paid requests are off (daily limit 0); 4 used today.");
  });

  it("doesn't claim only the local database is used when a paid service is on", () => {
    const off = recognitionNotices(summary({ acoustid_configured: false }));
    expect(off.find((n) => n.id === "acoustid")?.title).toBe("Only your own fingerprint database is used");
    const on = recognitionNotices(
      summary({ acoustid_configured: false, services: [{ id: "audd", name: "AudD", configured: true, enabled: true }] }),
    );
    const notice = on.find((n) => n.id === "acoustid")!;
    expect(notice.title).toBe("AcoustID isn’t set up");
    expect(notice.body).toMatch(/then asks AudD/);
    expect(notice.body).toContain("Settings → Integrations → API keys");
  });
});

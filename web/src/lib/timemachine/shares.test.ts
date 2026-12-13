import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { cardContent, cardFileName, cardStrings } from "./cards";
import { ALL_REDACTED, bytesText, isSharingOff, recipientText, shareKeys, subjectLabel, subjectRedactions } from "./shares";
import { hiddenRows, snapshotDate, snapshotModel, snapshotSpan } from "./snapshots";

describe("share switches", () => {
  it("keeps every switch on except the ones turned off that matter for the subject", () => {
    expect(subjectRedactions("memory", { notes: false, source_names: false })).toEqual({ ...ALL_REDACTED, notes: false });
    expect(subjectRedactions("era", {})).toEqual(ALL_REDACTED);
    expect(subjectRedactions("comparison", { chapter_names: false })).toEqual({ ...ALL_REDACTED, chapter_names: false });
  });

  it("keys a preview by its switches and title", () => {
    const a = shareKeys.preview({ kind: "memory", id: "m1" }, ALL_REDACTED, "");
    const b = shareKeys.preview({ kind: "memory", id: "m1" }, { ...ALL_REDACTED, notes: false }, "");
    expect(a).not.toEqual(b);
    expect(shareKeys.preview({ kind: "on_this_day", id: null }, ALL_REDACTED, "x")[0]).toBe("timemachine");
  });

  it("names recipients, sizes and refusals", () => {
    expect(recipientText({ kind: "role", user_id: null, role: "user", name: null }, () => "User")).toBe("Everyone with the role User");
    expect(recipientText({ kind: "user", user_id: "u", role: null, name: "Alex" }, () => "")).toBe("Alex");
    expect(bytesText(900)).toBe("900 bytes");
    expect(bytesText(2048)).toBe("2 KB");
    expect(subjectLabel("memory")).toBe("Memory");
    expect(subjectLabel("odd")).toBe("Shared from Time Machine");
    expect(isSharingOff(new ApiError({ status: 403, code: "forbidden", message: "off", details: { reason: "sharing_off" } }))).toBe(true);
    expect(isSharingOff(new ApiError({ status: 403, code: "demo_restricted", message: "demo" }))).toBe(false);
  });
});

describe("snapshots as people read them", () => {
  it("reads dates as days, months or years", () => {
    expect(snapshotDate("2017-06")).toBe("June 2017");
    expect(snapshotDate("2017")).toBe("2017");
    expect(snapshotSpan("2017-06", "2017-06")).toBe("June 2017");
    expect(snapshotSpan("2017-06", "2018-01")).toBe("June 2017 – January 2018");
    expect(snapshotDate(null)).toBeNull();
  });

  it("shows a memory with its owner's words and what the recipient can't access", () => {
    const model = snapshotModel(
      {
        kind: "memory",
        title: "Summer in Lisbon",
        written_by: "owner",
        date: { precision: "month", text: "2017-06", label: "June 2017" },
        note: "Every night.",
        tags: ["summer"],
        refs: [
          { kind: "track", title: "Song", artist: "Band", album: "Album", available: true, track_id: "t1", duration_ms: 187_000 },
          { kind: "album", hidden: true, label: "An album you can't access" },
          { kind: "chapter", label: "A life chapter", start_day: "2016-09", end_day: "2018-06", available: true },
          { kind: "range", start: "2017-06", end: "2017-08", available: true },
        ],
      },
      "fallback",
    );
    expect(model.title).toBe("Summer in Lisbon");
    expect(model.subtitle).toBe("June 2017");
    expect(model.writtenByOwner).toBe(true);
    expect(model.note).toBe("Every night.");
    expect(model.sections[0].rows.map((r) => r.label)).toEqual(["Song", "An album you can't access", "A life chapter", "June 2017 – August 2017"]);
    expect(model.sections[0].rows[0].detail).toBe("Band · Album · 3:07");
    expect(hiddenRows(model)).toBe(1);
  });

  it("shows an era, a comparison, a soundtrack and On This Day", () => {
    const era = snapshotModel({ kind: "era", title: "Synthwave era", start: "2018-01", end: "2019-06", origin: "detected", plays: 120, summary: [{ text: "Synthwave was 46% of plays." }], top_artists: [{ label: "Perturbator", share: 0.3 }], recordings: [{ title: "Song", artist: "Band", plays: 12 }] }, "x");
    expect(era.subtitle).toBe("January 2018 – June 2019");
    expect(era.facts.find((f) => f.label === "Plays")?.value).toBe("120 plays");
    expect(era.sections.map((s) => s.title)).toEqual(["What it was like", "Top artists", "Most played"]);

    const comparison = snapshotModel(
      {
        kind: "comparison",
        label: "Taste comparison",
        periods: [
          { label: "2019", start_day: "2019-01", end_day: "2019-12", coverage: { state: "partial", sources: null }, totals: { plays: 10 }, scalars: { plays_per_day: 0.5 } },
          { label: "Now", start_day: "2025-12", end_day: "2026-12", coverage: { state: "sufficient", sources: ["Last.fm"] }, totals: { plays: 20 }, scalars: {} },
        ],
        dimensions: { genres: { items: [{ key: "rock", label: "Rock", values: [{ share: 0.5 }, { share: 0.25 }] }] } },
        warnings: [],
      },
      "A taste comparison",
    );
    expect(comparison.title).toBe("2019 and Now");
    expect(comparison.sections[0].rows[0].detail).toContain("Partly covered");
    expect(comparison.sections[0].rows[1].detail).toContain("From Last.fm");
    expect(comparison.sections[1]).toEqual({ title: "Genres", rows: [{ label: "Rock", detail: "2019: 50% · Now: 25%", hidden: false }] });

    const mix = snapshotModel({ kind: "mix_snapshot", name: "Summer 2019", periods: [{ label: "Summer 2019" }], coverage: { state: "sufficient", warnings: ["paused"] }, entries: [{ position: 0, title: "Song", artist: "Band", played_at: "2019-07" }, { position: 1, hidden: true, label: "A recording you can't access" }] }, "x");
    expect(mix.title).toBe("Summer 2019");
    expect(mix.sections[0].rows[0].detail).toBe("Band · July 2019");
    expect(mix.warnings).toEqual(["Listening history was paused for part of this time."]);

    const today = snapshotModel({ kind: "on_this_day", day: "2026-12", years: [{ year: 2019, date: "2019-12", years_ago: 7, exact: { items: [{ title: "Song", artist: "Band" }] }, artists: [] }] }, "On This Day");
    expect(today.sections[0].title).toBe("December 2019 · 7 years ago");
    expect(snapshotModel({ kind: "something_new" }, "Shared")).toMatchObject({ title: "Shared", sections: [] });
  });

  it("reads what a recipient's restrictions hide: nodes keep their type and numbers, never a title", () => {
    const rewind = snapshotModel(
      {
        kind: "rewind",
        name: "An artist's era",
        period: { label: "An artist's era" },
        totals: { plays: 40 },
        cards: [
          { type: "top_track", hidden: true, label: "A recording you can't access", plays: 12 },
          { type: "top_artist", artist: { id: "a2", name: "Open Artist" }, artist_id: "a2", plays: 9 },
          { type: "top_composition", hidden: true, label: "A song you can't access", plays: 5, versions: 2 },
        ],
      },
      "x",
    );
    expect(rewind.title).toBe("An artist's era");
    expect(rewind.sections[0].rows).toEqual([
      { label: "A recording you can't access", detail: "Top recording · 12 plays", hidden: true },
      { label: "Open Artist", detail: "Top artist · 9 plays", hidden: false },
      { label: "A song you can't access", detail: "Top song · 5 plays", hidden: true },
    ]);
    expect(hiddenRows(rewind)).toBe(2);

    const era = snapshotModel({ kind: "era", title: "An artist's era", top_artists: [{ hidden: true, label: "An artist you can't access", share: 0.4 }] }, "x");
    expect(era.sections[0].rows[0]).toEqual({ label: "An artist you can't access", detail: "40% of plays", hidden: true });

    const journey = snapshotModel({ kind: "artist_journey", plays: 80, hidden: true, label: "An artist you can't access" }, "An artist journey");
    expect(journey.title).toBe("An artist journey");
    expect(journey.sections[0].rows).toEqual([{ label: "An artist you can't access", detail: null, hidden: true }]);
    expect(hiddenRows(journey)).toBe(1);

    const memory = snapshotModel({ kind: "memory", title: "Night", refs: [{ kind: "session", label: "Evening session", day: "2019-06", sources: ["Played in Sonara", "Last.fm"], available: true }] }, "x");
    expect(memory.sections[0].rows[0].detail).toBe("Listening session · June 2019 · From Played in Sonara, Last.fm");
  });

  it("draws cards from what recipients would see, never hidden rows", () => {
    const model = snapshotModel({ kind: "mix_snapshot", name: "Road trip", entries: [{ title: "Song", artist: "Band" }, { hidden: true, label: "A recording you can't access" }] }, "x");
    const card = cardContent(model);
    expect(card.list).toEqual(["Song · Band"]);
    expect(card.eyebrow).toBe("Soundtrack");
    expect(cardStrings(card)).toContain("Road trip");
    expect(cardFileName("Road trip!", "square")).toBe("sonara-road-trip-square.png");
  });
});

import { describe, expect, it } from "vitest";
import { tmItem, tmReference } from "@/components/timemachine/shared/test-fixtures";
import { approxError, approxLabel, changePrecision, parseApprox, rangeError } from "./approx";
import { chapterColor, chapterToken, cleanTags } from "./chapters";
import { imageFileError, imageSrc } from "./images";
import { dateFields, dateModeOf, memoryExport, memoryTitle, type Memory } from "./memories";
import { isJobAnswer, jobMixId, soundtrackName } from "./period-soundtrack";
import { releaseNote, wishlistBody } from "./recommendations";
import { draftFromReference, referenceDetail, referenceHref, referenceInput, referencesToSend, type Reference } from "./references";

function ref(over: Partial<Reference> = {}): Reference {
  return { id: "r1", position: 0, kind: "album", target_id: "a1", key: null, status: "available", status_label: null, label: "Discovery", subtitle: "Daft Punk", from_snapshot: false, item: null, data: {}, ...over };
}

function memory(over: Partial<Memory> = {}): Memory {
  return {
    id: "m1",
    title: "Summer in Lisbon",
    note: "We played it every night.",
    written_by: "you",
    image: null,
    date: { start: "2017-06-01", end: "2017-08-31", precision: "range", text: "2017-06-01..2017-08-31", label: "1 June 2017 to 31 August 2017" },
    tags: ["summer"],
    remind_on: null,
    refs_count: 1,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    refs: [ref()],
    ...over,
  };
}

describe("approximate dates", () => {
  it("parses years, months and days from 1900 to 2100", () => {
    expect(parseApprox("2015")).toEqual({ precision: "year", text: "2015", first: "2015-01-01", last: "2015-12-31" });
    expect(parseApprox("2016-02")?.last).toBe("2016-02-29");
    expect(parseApprox("2015-09-01")?.precision).toBe("day");
    expect(parseApprox("2015-02-30")).toBeNull();
    expect(parseApprox("1899")).toBeNull();
    expect(parseApprox("2015/09")).toBeNull();
  });

  it("reads them in words and says what's wrong", () => {
    expect(approxLabel("2015-09")).toBe("September 2015");
    expect(approxLabel("2015-09-01")).toBe("1 September 2015");
    expect(approxError("", "the start")).toBe("Enter the start.");
    expect(approxError("15")).toMatch(/a year, a month or a day/);
    expect(approxError("2015")).toBeNull();
    expect(rangeError("2016", "2015-12")).toBe("The end comes before the start.");
    expect(rangeError("2015-12", "2015")).toBeNull();
    expect(changePrecision("2015-09-01", "month", 2020)).toBe("2015-09");
    expect(changePrecision("", "day", 2020)).toBe("2020-01-01");
  });
});

describe("chapters, images and memories", () => {
  it("cleans tags as the server keeps them", () => {
    expect(cleanTags(" Road  Trip, summer,road trip ,, " + "x".repeat(50))).toEqual(["road trip", "summer", "x".repeat(40)]);
  });

  it("colours a chapter from the theme's chart tokens, the same each time", () => {
    expect(chapterToken("c1")).toBe(chapterToken("c1"));
    expect(chapterColor("c1")).toBe(`var(${chapterToken("c1")})`);
  });

  it("checks images before uploading", () => {
    expect(imageFileError({ type: "image/heic", size: 10 })).toMatch(/JPEG, PNG, WebP or GIF/);
    expect(imageFileError({ type: "image/png", size: 21 * 1024 * 1024 })).toMatch(/20 MB/);
    expect(imageFileError({ type: "image/webp", size: 1000 })).toBeNull();
    expect(imageSrc({ id: "i1" })).toBe("/api/v1/timemachine/images/i1");
  });

  it("names untitled memories like the server and builds the date fields", () => {
    expect(memoryTitle({ title: "  " })).toBe("A memory");
    expect(dateModeOf(null)).toBe("none");
    expect(dateModeOf(memory().date)).toBe("range");
    expect(dateFields("one", " 2015-09 ", "", "")).toEqual({ date: "2015-09" });
    expect(dateFields("range", "", "2017-06", "")).toEqual({ date_from: "2017-06", date_to: "2017-06" });
    expect(dateFields("none", "2015", "", "")).toEqual({ date: null });
  });

  it("exports a memory as the person's own JSON, without image files or addresses", () => {
    const { fileName, json } = memoryExport(memory({ image: { id: "i1", mime: "image/webp", width: 10, height: 10, bytes: 100, created_at: "2026-01-01T00:00:00Z", url: "/api/v1/timemachine/images/i1" } }));
    expect(fileName).toBe("sonara-memory-summer-in-lisbon.json");
    const body = JSON.parse(json);
    expect(body.memory.written_by).toBe("you");
    expect(body.memory.image).toEqual({ id: "i1", width: 10, height: 10 });
    expect(json).not.toContain("/api/v1");
    expect(body.memory.references[0]).toMatchObject({ kind: "album", label: "Discovery" });
  });
});

describe("references", () => {
  it("sends a reference again only when its target can still be referred to", () => {
    expect(referenceInput(ref())).toEqual({ kind: "album", id: "a1" });
    expect(referenceInput(ref({ status: "gone" }))).toBeNull();
    expect(referenceInput(ref({ status: "hidden", label: null, target_id: null }))).toBeNull();
    expect(referenceInput(ref({ kind: "range", target_id: null, status: "gone", data: { start: "2015", end: "2016" } }))).toEqual({ kind: "range", start: "2015", end: "2016" });
    expect(referenceInput(ref({ kind: "recording", target_id: null, key: "x:abc", label: "Song", subtitle: "Someone" }))).toEqual({ kind: "recording", key: "x:abc", title: "Song", artist: "Someone" });
    expect(referenceInput(ref({ kind: "session", target_id: "ev1", data: { gap_min: 30 } }))).toEqual({ kind: "session", id: "ev1", gap_min: 30 });
  });

  it("keeps each target once and drops what can't be kept", () => {
    const drafts = [draftFromReference(ref()), draftFromReference(ref({ id: "r2" })), draftFromReference(ref({ id: "r3", status: "gone", status_label: "No longer in your library" }))];
    expect(drafts[2]).toMatchObject({ keepable: false, status: "No longer in your library" });
    expect(referencesToSend(drafts)).toEqual([{ kind: "album", id: "a1" }]);
  });

  it("links to pages that exist and describes sessions", () => {
    expect(referenceHref(ref(), { eras: true, chapters: true })).toBe("/albums/a1");
    expect(referenceHref(ref({ kind: "era", target_id: "e1" }), { eras: false, chapters: true })).toBeNull();
    expect(referenceHref(ref({ kind: "chapter", target_id: "c1" }), { eras: false, chapters: true })).toBe("/time-machine/chapters/c1");
    expect(referenceHref(ref({ status: "gone" }), { eras: true, chapters: true })).toBeNull();
    expect(referenceDetail(ref({ kind: "session", data: { plays: 12, approximate: true } }))).toBe("12 plays · approximate times · reconstructed from your plays");
    expect(referenceDetail(ref({ kind: "session", data: { plays: 3, sources: ["Played in Sonara", "Last.fm"] } }))).toBe("3 plays · from Played in Sonara, Last.fm · reconstructed from your plays");
  });
});

describe("nostalgia recommendations", () => {
  it("adds references to the wishlist by recording id, else by name; never playable tracks", () => {
    expect(wishlistBody(tmItem(1))).toBeNull();
    expect(wishlistBody(tmReference(2, "not_imported"))).toEqual({ title: "Gone 2", artists: ["Someone 2"], album: "Old album 2" });
    const outside = tmReference(3, "not_imported", { reference: { title: "X", artist: null, album: null, external_recording_id: "x1", reason: "not_imported", reason_label: "" } });
    expect(wishlistBody(outside)).toEqual({ recording_id: "x1" });
  });

  it("names Watch releases as later releases, not listens", () => {
    expect(releaseNote(tmItem(1))).toBeNull();
    expect(releaseNote(tmReference(1, "not_imported", { evidence: { kinds: ["recommended"], source: "watch", release_date: "2021-03-03" } }))).toBe("Released 2021-03-03, from Sonara Watch");
  });
});

describe("period soundtracks", () => {
  it("tells a finished mix from a job and finds the mix a job made", () => {
    expect(isJobAnswer({ job: { id: "j1" } } as never)).toBe(true);
    expect(isJobAnswer({ mix: { id: "x" }, snapshot: {} } as never)).toBe(false);
    expect(jobMixId({ status: "completed", result: { mix_id: "x1" } })).toBe("x1");
    expect(jobMixId({ status: "running", result: { mix_id: "x1" } })).toBeNull();
    expect(jobMixId({ status: "completed", result: {} })).toBeNull();
    expect(soundtrackName("Synthwave era")).toBe("Soundtrack of Synthwave era");
    expect(soundtrackName("x".repeat(300))).toHaveLength(200);
  });
});

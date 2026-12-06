import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  adoptApi,
  adoptKeys,
  blankRow,
  defaultMode,
  guessStyle,
  isSelected,
  libraryMode,
  mediaChoice,
  mediaOptions,
  mediaPlanChange,
  modeProblem,
  modesInUse,
  phaseText,
  rowProblem,
  runState,
  setLibraryMode,
  setSelected,
  suggestionRow,
  validationSummary,
  type PathValidation,
} from "./adopt";
import type { PlanView } from "./types";

const calls: { method: string; path: string; body?: unknown; query?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const read = (method: string) => (path: string, options?: { query?: unknown }) => {
    calls.push({ method, path, ...(options?.query ? { query: options.query } : {}) });
    return Promise.resolve({});
  };
  const write = (method: string) => (path: string, body?: unknown, options?: { query?: unknown }) => {
    calls.push({ method, path, ...(body !== undefined ? { body } : {}), ...(options?.query ? { query: options.query } : {}) });
    return Promise.resolve({});
  };
  return { api: { get: read("get"), delete: read("delete"), post: write("post"), put: write("put"), patch: write("patch") }, apiRequest: vi.fn() };
});

beforeEach(() => {
  calls.length = 0;
});

type PlanBits = Pick<PlanView, "categories" | "media_mode">;
const plan = (categories: PlanView["categories"], media_mode: PlanView["media_mode"] = null): PlanBits => ({ categories, media_mode });
const LIBS = [
  { source_id: ".", kind: "folder" },
  { source_id: "Jazz", kind: "sub_folder" },
  { source_id: "Rock", kind: "sub_folder" },
];

describe("plan media options", () => {
  it("reads the plan's options leniently, the way the server does", () => {
    const options = mediaOptions(plan({ media: { enabled: true, options: { libraries: { ".": {}, Jazz: "move", Odd: "teleport", Bad: { mode: "x", location_id: "loc" } }, authorize_move: "yes", verify: "size", keep: 1 } } }));
    expect(options.libraries).toEqual({ ".": {}, Jazz: { mode: "move" }, Odd: {}, Bad: { location_id: "loc" } });
    expect(options.authorize_move).toBe(false); // only `true` authorizes a move
    expect(options.verify).toBe("size");
    expect(options.keep).toBe(1); // unknown keys are kept
    expect(mediaOptions(plan({ media: { enabled: true, options: { libraries: ["A", 3, "B"] } } })).libraries).toEqual({ A: {}, B: {} });
    expect(mediaOptions(plan({})).libraries).toBeUndefined();
    expect(mediaOptions(plan({})).verify).toBe("checksum");
  });

  it("takes the default mode from the category, then the plan, then read-only", () => {
    expect(defaultMode(plan({ media: { enabled: true, media_mode: "copy", options: {} } }, "move"))).toBe("copy");
    expect(defaultMode(plan({ media: { enabled: true, options: {} } }, "zero_copy"))).toBe("zero_copy");
    expect(defaultMode(plan({ media: { enabled: true, options: { mode: "cloud" } } }))).toBe("cloud");
    expect(defaultMode(plan({}))).toBe("read_only");
    expect(mediaChoice(plan({ media: { enabled: false, options: {} } }))).toBeNull();
  });

  it("adopts every library but folders inside a folder source until some are picked", () => {
    const none = mediaOptions(plan({}));
    expect(LIBS.map((l) => isSelected(none, l))).toEqual([true, false, false]);
    const jazz = setSelected(none, LIBS, "Jazz", true);
    expect(jazz.libraries).toEqual({ ".": {}, Jazz: {} });
    const without = setSelected(jazz, LIBS, ".", false);
    expect(LIBS.map((l) => isSelected(without, l))).toEqual([false, true, false]);
  });

  it("gives a library its own mode and takes it back", () => {
    const options = setLibraryMode(mediaOptions(plan({})), LIBS, "Rock", "copy");
    expect(options.libraries).toEqual({ ".": {}, Rock: { mode: "copy" } });
    expect(libraryMode(options, "read_only", "Rock")).toBe("copy");
    expect(libraryMode(options, "read_only", ".")).toBe("read_only");
    expect([...modesInUse(options, "read_only", LIBS)].sort()).toEqual(["copy", "read_only"]);
    expect(setLibraryMode(options, LIBS, "Rock", null).libraries?.Rock).toEqual({});
  });

  it("saves media options into the plan's categories, keeping the others", () => {
    const current = plan({ playlists: { enabled: true, options: { x: 1 } }, media: { enabled: true, options: { mode: "copy" } } });
    const change = mediaPlanChange(current, "move", { libraries: { ".": {} }, location_id: undefined, authorize_move: false, verify: "checksum" });
    expect(change.categories.playlists).toEqual({ enabled: true, options: { x: 1 } });
    expect(change.categories.media).toEqual({ enabled: true, media_mode: "move", options: { libraries: { ".": {} }, verify: "checksum" } });
    expect(mediaPlanChange(plan({}), "copy", { location_id: "loc", authorize_move: true }).categories.media?.options).toEqual({ location_id: "loc", authorize_move: true });
  });
});

describe("what a mode needs", () => {
  const dest = { id: "d", name: "Archive", enabled: true, writable: true, local: true };
  it("explains why a copy, move or cloud copy can't run", () => {
    expect(modeProblem("read_only", { destination: null, authorizeMove: false, adapter: "plex" })).toBeNull();
    expect(modeProblem("copy", { destination: null, authorizeMove: false, adapter: "plex" })).toMatch(/Choose the storage location/);
    expect(modeProblem("cloud", { destination: null, authorizeMove: false, adapter: "s3" })).toBeNull(); // adopted where it is
    expect(modeProblem("copy", { destination: { ...dest, enabled: false }, authorizeMove: false, adapter: "plex" })).toMatch(/turned off/);
    expect(modeProblem("copy", { destination: { ...dest, writable: false }, authorizeMove: false, adapter: "plex" })).toMatch(/read-only/);
    expect(modeProblem("cloud", { destination: dest, authorizeMove: false, adapter: "plex" })).toMatch(/cloud mode copies to a cloud location/);
    expect(modeProblem("copy", { destination: dest, authorizeMove: false, adapter: "s3", sourceLocationId: "d" })).toMatch(/already/);
    expect(modeProblem("move", { destination: dest, authorizeMove: false, adapter: "plex" })).toMatch(/authorize/);
    expect(modeProblem("move", { destination: dest, authorizeMove: true, adapter: "plex" })).toBeNull();
    expect(modeProblem("copy", { destination: dest, authorizeMove: false, adapter: "plex" })).toBeNull();
  });
});

describe("path mapping rows", () => {
  it("guesses the style a folder is written in", () => {
    expect(guessStyle("D:\\Music")).toBe("windows");
    expect(guessStyle("c:/music")).toBe("windows");
    expect(guessStyle("\\\\nas\\music")).toBe("unc");
    expect(guessStyle("s3://bucket/music")).toBe("s3");
    expect(guessStyle("file:///C:/Music")).toBe("windows");
    expect(guessStyle("file://nas/share")).toBe("unc");
    expect(guessStyle("file:///music")).toBe("posix");
    expect(guessStyle("/volume1/music")).toBe("posix");
    expect(blankRow("\\\\nas\\m")).toMatchObject({ style: "unc", case_insensitive: true, unicode_form: "nfc", library_root_id: "" });
  });

  it("says why a row can't be saved", () => {
    const row = { ...blankRow("/music"), library_root_id: "root" };
    expect(rowProblem(row)).toBeNull();
    expect(rowProblem({ ...row, source_prefix: " " })).toMatch(/Enter the folder/);
    expect(rowProblem({ ...row, library_root_id: "" })).toMatch(/Choose the Sonara library/);
    expect(rowProblem({ ...row, dest_prefix: "a/../../b" })).toMatch(/up a level/);
    expect(rowProblem({ ...row, dest_prefix: "/abs" })).toMatch(/relative/);
    expect(rowProblem({ ...row, dest_prefix: "C:\\x" })).toMatch(/relative/);
    expect(rowProblem({ ...row, source_prefix: "/" + "x".repeat(1000) })).toMatch(/too long/);
  });

  it("turns a suggestion into a row that still needs a library when none was found", () => {
    expect(suggestionRow({ source_prefix: "D:\\Music", style: "windows", case_insensitive: true, unicode_form: "nfc", reason: "r" })).toEqual({
      source_prefix: "D:\\Music",
      style: "windows",
      case_insensitive: true,
      unicode_form: "nfc",
      library_root_id: "",
      dest_prefix: "",
    });
  });

  it("sums a validation up in words", () => {
    const base: PathValidation = { sampled: 10, mapped: 7, unmapped: 2, missing: 1, refused: 1, ambiguous: 0, catalogued: 5, libraries: 1, examples: [], note: null };
    expect(validationSummary(base)).toBe("7 of 10 sampled files resolve, 1 point where there's no file, 2 aren't covered by a mapping.");
    expect(validationSummary({ ...base, sampled: 0, note: "No paths yet." })).toBe("No paths yet.");
  });
});

describe("words for states", () => {
  it("names scan and copy states and the media step's phase", () => {
    expect(runState("completed_with_errors")).toEqual({ label: "Done with problems", tone: "warning" });
    expect(runState("nothing").label).toBe("Nothing to copy");
    expect(runState("some_new_state").label).toBe("some new state");
    expect(phaseText("transfer")).toMatch(/Sonara Storage/);
    expect(phaseText(null)).toBeNull();
  });
});

describe("client", () => {
  it("calls the adoption routes", async () => {
    await adoptApi.libraries("s1");
    await adoptApi.suggestions("s1");
    await adoptApi.validate("s1", 200);
    await adoptApi.media("j1");
    await adoptApi.replicate("j1");
    expect(calls).toEqual([
      { method: "get", path: "/migration/sources/s1/libraries" },
      { method: "get", path: "/migration/sources/s1/path-mappings/suggestions" },
      { method: "post", path: "/migration/sources/s1/path-mappings/validate", query: { sample: 200 } },
      { method: "get", path: "/migration/jobs/j1/media" },
      { method: "post", path: "/migration/jobs/j1/media/replicate" },
    ]);
  });

  it("keeps its query keys under the source's and job's keys, so real-time refreshes reach them", () => {
    expect(adoptKeys.libraries("s1").slice(0, 4)).toEqual(["migration", "sources", "detail", "s1"]);
    expect(adoptKeys.media("j1").slice(0, 4)).toEqual(["migration", "jobs", "detail", "j1"]);
  });
});

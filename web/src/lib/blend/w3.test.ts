import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { challengeProgress, challengesApi, closesText, genrePeople, goalDescription, goalText, kindBlocked, madeChallenge, nextStep, refusalText, rightText, type Challenge } from "./challenges";
import { analysisEmpty, basisWords, coverageText, pairName, scoreText, whoText } from "./compatibility";
import { blendAccess, blendDetail, blendItem, blendReference } from "./fixtures";
import { changeWords, countedText, coverageWords, dayText, isoDay, monthLabel, newestRecap, recapPath, statisticsPeriods, type RecapListItem } from "./history";
import { blendKeys } from "./keys";
import { extensionChoices, kindOn, saveItemsAsPlaylist } from "./notifications";
import { staleKeys } from "./realtime";
import { basisFacts, habitText, includesSomething, percent, tasteFileName, withModule } from "./taste";

const { post, create } = vi.hoisted(() => ({ post: vi.fn(), create: vi.fn() }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  return { ...actual, api: { ...actual.api, post } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, playlistsApi: { ...actual.playlistsApi, create } };
});

beforeEach(() => {
  post.mockReset();
  create.mockReset();
});

const person = (name: string, over: Partial<{ member_id: string | null; you: boolean; color: number | null }> = {}) => ({ member_id: `m-${name}`, name, color: 1, you: false, ...over });

describe("taste", () => {
  it("writes shares and habits in plain words", () => {
    expect(percent(0.456)).toBe("46%");
    expect(percent(0.001)).toBe("under 1%");
    expect(percent(0)).toBe("0%");
    expect(habitText("repeats", 0.3)).toEqual({ label: "Played again", value: "30%", description: "Plays of music you had already played on an earlier day." });
    expect(habitText("plays_per_day", 12.345)?.value).toBe("12.3");
    expect(habitText("skips", null)).toBeNull();
  });

  it("says what the profile rests on and names the download like the server", () => {
    const basis = { source: "time_machine" as const, description: "", plays: 4210, plays_year: 320, likes: 1, first_on: null, last_on: null, imported: true, warnings: [] };
    expect(basisFacts(basis)).toEqual(["4,210 plays in all", "320 in the last 12 months", "1 like or good rating", "imported listening history included"]);
    expect(tasteFileName(new Date(2027, 0, 5))).toBe("sonara-taste-2027-01-05.json");
  });

  it("needs artists, tracks or genres in the document, and switches one taste extension", () => {
    const none = { artists: false, tracks: false, genres: false, history: true, historical: true, explicit_preference: true };
    expect(includesSomething(none)).toBe(false);
    expect(includesSomething({ ...none, genres: true })).toBe(true);
    expect(withModule(["a", "b"], "a", false)).toEqual(["b"]);
    expect(withModule(["b"], "a", true)).toEqual(["b", "a"]);
    expect(withModule(["a"], "a", true)).toEqual(["a"]);
  });
});

describe("compatibility", () => {
  it("says what a number rests on and how much of 100 it is", () => {
    expect(basisWords("measured")).toBe("From listening");
    expect(basisWords("chosen")).toBe("From likes and choices only");
    expect(basisWords(null)).toBeNull();
    expect(scoreText(63.6)).toBe("64 of 100");
  });

  it("says how many are in the score without saying who isn't", () => {
    expect(coverageText({ participants: 1, compared: 1, you_allow: true })).toBeNull();
    expect(coverageText({ participants: 3, compared: 3, you_allow: true })).toBe("All 3 participants are in the score.");
    const partial = coverageText({ participants: 12, compared: 9, you_allow: true })!;
    expect(partial).toMatch(/^9 of 12 participants are in the score\./);
    expect(partial).toContain("Nobody is told which.");
  });

  it("names people as the server gives them, with how many more there are", () => {
    expect(whoText({ people: [person("Ana"), person("You", { you: true })], others: 2 })).toBe("Ana, you and 2 others");
    expect(whoText({ people: [], others: 3 })).toBe("3 people");
    expect(whoText({ people: [person("Ana")], others: null })).toBe("Ana");
    expect(pairName({ people: [person("You", { you: true }), person("Ben")] })).toBe("Ben and you");
    expect(analysisEmpty({ sections: {} })).toBe(true);
    expect(analysisEmpty({ sections: { genres: { items: [{ id: "g", name: "Jazz", everyone: true, people: [], others: null }], hidden: 0 } } })).toBe(false);
  });
});

describe("history", () => {
  it("offers periods from the year the Blend began", () => {
    const options = statisticsPeriods("2025-06-01T00:00:00Z", new Date(2027, 1, 10));
    expect(options.map((o) => o.value)).toEqual(["all", "7d", "30d", "90d", "2027-02", "2027", "2026", "2025"]);
    expect(options.find((o) => o.value === "2027")?.label).toBe("This year (2027)");
  });

  it("writes days and months the same in every time zone", () => {
    expect(dayText("2027-01-31")).toBe("Jan 31, 2027");
    expect(dayText("2027-01-31", "long")).toBe("January 31, 2027");
    expect(monthLabel("2027-03", "long")).toBe("March 2027");
    expect(changeWords(4)).toBe("up 4");
    expect(changeWords(-2)).toBe("down 2");
    expect(changeWords(0)).toBe("the same");
    expect(countedText({ participants: 3, of: 4 })).toBe("3 of 4 participants are counted");
    expect(countedText({ participants: 4, of: 4 })).toBe("All 4 participants are counted");
  });

  it("says which day a moment is in the Blend's time zone", () => {
    const evening = new Date("2026-12-18T01:15:00Z"); // still the 17th in New York
    expect(isoDay(evening, "America/New_York")).toBe("2026-12-17");
    expect(isoDay(evening, "UTC")).toBe("2026-12-18");
    expect(isoDay(new Date("2026-12-17T20:00:00Z"), "Asia/Tokyo")).toBe("2026-12-18");
    expect(isoDay(new Date(2026, 11, 17, 23, 0), "Not/AZone")).toBe("2026-12-17"); // local time
  });

  it("finds the newest Blend Rewind that was made, and its address", () => {
    const r = (kind: RecapListItem["kind"], key: string, last: string, made: boolean): RecapListItem => ({ kind, period_key: key, label: key, first_day: last, last_day: last, finished: true, generated_at: made ? "2027-01-01T00:00:00Z" : null, plays: 1, listened_ms: 1 });
    const items = [r("lifetime", "all", "2027-02-10", true), r("month", "2027-01", "2027-01-31", true), r("month", "2027-02", "2027-02-28", false), r("year", "2026", "2026-12-31", true)];
    expect(newestRecap(items)?.period_key).toBe("2027-01");
    expect(newestRecap([r("lifetime", "all", "2027-02-10", true)])?.period_key).toBe("all");
    expect(recapPath("b1", "month", "2027-01")).toBe("/blends/b1/history/rewind/month/2027-01");
  });

  it("says in counts whose listening a reconstruction has and how much of the time it covers", () => {
    const c = { participants: 2, of: 3, sufficient: 1, partial: 1, none: 1 };
    expect(coverageWords(c)).toBe("The listening of 2 of 3 participants is in it. Their listening history covers all of that time for 1 person, part of it for 1 and none of it for 1.");
    expect(coverageWords({ ...c, of: 2, sufficient: 2, partial: 0, none: 0 })).toBe("The listening of all 2 participants is in it. Their listening history covers all of that time for 2 people.");
    expect(coverageWords({ ...c, participants: 1, of: 1, sufficient: 0, partial: 1, none: 0 })).toBe("The listening of the only participant is in it. Their listening history covers part of that time for 1 person.");
    expect(coverageWords({ ...c, sufficient: 0, partial: 0, none: 0 })).toBe("The listening of 2 of 3 participants is in it.");
    expect(coverageWords(null)).toBeNull();
  });
});

const challenge = (over: Partial<Challenge> = {}): Challenge => ({
  id: "c1",
  kind: "who_added",
  label: "Who added it?",
  description: "",
  quiz: true,
  status: "open",
  created_at: "2027-01-01T00:00:00Z",
  closes_at: null,
  created_by: null,
  can_manage: false,
  questions: 5,
  difficulty: "normal",
  goal: null,
  mine: null,
  results: [],
  ...over,
});

describe("challenges", () => {
  it("tells a challenge made at once from one whose questions are being written", async () => {
    post.mockResolvedValueOnce(challenge());
    expect(await challengesApi.create("b1", { kind: "who_added" })).toEqual({ challenge: challenge(), job: null });
    const job = { id: "j1", kind: "challenge" };
    post.mockResolvedValueOnce({ job });
    expect(await challengesApi.create("b1", { kind: "module" })).toEqual({ challenge: null, job });
  });

  it("knows some reasons a kind can't be started before asking, and shows the server's otherwise", () => {
    const blend = blendDetail();
    expect(kindBlocked("like_together", { ...blend, settings: { ...blend.settings, voting: { ...blend.settings.voting, enabled: false } } })).toMatch(/voting is turned off/);
    expect(kindBlocked("who_added", { ...blend, status: "archived" })).toMatch(/archived/);
    expect(kindBlocked("who_added", blend)).toBeNull();
    expect(kindBlocked("who_added", { ...blend, status: "expired", access: blendAccess(["view"]) })).toMatch(/has ended/);
    // the need, not the role: viewers don't have `take_part`
    expect(kindBlocked("who_added", { ...blend, access: blendAccess(["view"]) })).toBe("Viewers listen along. Ask the owner to make you a participant.");
    const viewer = blendDetail({ role: "viewer", me: { ...blend.me!, role: "viewer" } });
    expect(kindBlocked("who_added", { ...viewer, access: blendAccess(["view"]) })).toMatch(/Viewers listen along/);
    expect(kindBlocked("who_added", { ...viewer, access: blendAccess(["view", "take_part"]) })).toBeNull();
    expect(kindBlocked("module", blend)).toMatch(/no extension that writes questions/);
    expect(kindBlocked("module", blend, true)).toBeNull();
    expect(madeChallenge({ challenge_id: "c9", warnings: [{ code: "module_failed:q", message: "It didn’t answer." }, "junk"] })).toEqual({ id: "c9", warnings: ["It didn’t answer."] });
    expect(madeChallenge({})).toEqual({ id: null, warnings: [] });
    const refused = new ApiError({ status: 422, code: "validation_error", message: "Invalid", details: { fields: { kind: ["it takes at least two people"] } } });
    expect(refusalText(refused)).toBe("it takes at least two people");
    expect(refusalText(new ApiError({ status: 409, code: "conflict", message: "There are already 20 open challenges." }))).toBe("There are already 20 open challenges.");
    expect(refusalText(new Error("x"))).toBeNull();
  });

  it("says how far a quiz or a goal is", () => {
    expect(rightText(3, 5)).toBe("3 of 5 right");
    expect(rightText(0, 0)).toBeNull();
    const goal = { target: 10, progress: 4, reached: false, genre: null, person: null };
    expect(goalText(goal, "like_together")).toBe("4 of 10 tracks");
    expect(goalText({ ...goal, progress: null }, "explore_genre")).toBe("Goal: 10 plays");
    expect(goalDescription({ ...goal, genre: { id: "g", name: "Jazz" }, person: person("Ana") }, "explore_genre")).toBe("Play 10 tracks of Jazz, one of Ana’s favorite genres.");
    const mine = { started_at: "x", finished_at: null, correct: 2, answered: 3, score: 200, next_question: 3, progress: 6 };
    expect(challengeProgress(challenge({ mine }))).toBe("2 of 3 right");
    expect(challengeProgress(challenge())).toBe("5 questions");
    expect(challengeProgress(challenge({ kind: "explore_genre", quiz: false, goal: { ...goal, progress: null }, mine }))).toBe("6 of 10 plays");
  });

  it("knows what comes next and when it closes", () => {
    expect(nextStep(challenge())).toBe("start");
    expect(nextStep(challenge({ status: "closed" }))).toBe("closed");
    const mine = { started_at: "x", finished_at: null, correct: 0, answered: 0, score: 0, next_question: 0, progress: null };
    expect(nextStep(challenge({ mine }))).toBe("continue");
    expect(nextStep(challenge({ mine: { ...mine, next_question: null, finished_at: "y" } }))).toBe("results");
    expect(closesText(challenge())).toBe("Open until someone closes it");
    expect(closesText(challenge({ closes_at: "2027-03-03T12:00:00Z" }), new Date(2027, 0, 1))).toBe("Open until Mar 3");
    expect(closesText(challenge({ status: "closed" }))).toBe("Closed");
  });

  it("offers only named participants other than you as whose genre it is", () => {
    const people = [
      { ...person("You", { you: true }), anonymous: false, kind: "user" as const, role: "owner" as const, member_id: "m-me" },
      { ...person("Ana"), anonymous: false, kind: "user" as const, role: "participant" as const, member_id: "m-ana" },
      { ...person("Participant", { color: null }), anonymous: true, kind: "user" as const, role: "participant" as const, member_id: "m-secret" },
      { ...person("Gil"), anonymous: false, kind: "guest" as const, role: "guest" as const, member_id: "m-gil" },
      { ...person("Vi"), anonymous: false, kind: "user" as const, role: "viewer" as const, member_id: "m-vi" },
    ];
    expect(genrePeople(people)).toEqual([{ member_id: "m-ana", name: "Ana" }]);
  });
});

describe("notifications and extensions", () => {
  it("follows your Blend settings for a kind nobody chose here", () => {
    const choices = { muted: false, kinds: { recap_ready: null, milestone: false }, defaults: { recap_ready: true, milestone: true } };
    expect(kindOn(choices, "recap_ready")).toBe(true);
    expect(kindOn(choices, "milestone")).toBe(false);
  });

  it("sends the whole list of extensions with their settings", () => {
    const list = extensionChoices([{ module_id: "m", key: "k", config: { a: 1 } }, { module_id: "n", key: "j" }]);
    expect(list).toEqual([{ module_id: "m", key: "k", config: { a: 1 } }, { module_id: "n", key: "j", config: {} }]);
  });

  it("saves only what can be played as a playlist, and says what was left out", async () => {
    create.mockResolvedValue({ id: "p1", name: "Ours" });
    const saved = await saveItemsAsPlaylist("Ours", [blendItem(0), blendReference(1), blendItem(2)]);
    expect(create).toHaveBeenCalledWith({ name: "Ours", track_ids: ["t0", "t2"] });
    expect(saved).toEqual({ playlist_id: "p1", name: "Ours", added: 2, left_out: 1 });
  });

  it("refreshes the challenges when a challenge job finishes", () => {
    const keys = staleKeys({ type: "blend.job.updated", payload: { blend_id: "b1", kind: "challenge", status: "completed" } });
    expect(keys).toContainEqual(blendKeys.history("b1"));
  });
});

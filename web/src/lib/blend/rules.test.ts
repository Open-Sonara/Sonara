import { describe, expect, it } from "vitest";
import { blendDetail, blendSettings } from "./fixtures";
import { applyChanges, changedPaths, draftChanges, draftErrors, draftOf, hasChanges, objectChanges, pathLabel, pathLabels, rebase, same, settingsProblems } from "./rules";
import type { BlendSettings } from "./types";

const LIMITS = { max_tracks: 200, max_participants: 12 };
const withRules = (changes: Partial<BlendSettings["rules"]>, rest: Partial<BlendSettings> = {}): BlendSettings => ({ ...blendSettings, ...rest, rules: { ...blendSettings.rules, ...changes } });

describe("changes as the server merges them", () => {
  it("compares JSON values whatever the key order", () => {
    expect(same({ a: 1, b: [1, { c: 2 }] }, { b: [1, { c: 2 }], a: 1 })).toBe(true);
    expect(same([1, 2], [2, 1])).toBe(false);
    expect(same({ a: null }, {})).toBe(false);
  });

  it("sends objects only with what differs, and lists whole", () => {
    const before = { rules: { length: { unit: "tracks", value: 50 }, decades: [1990] }, mode: "balanced" };
    const after = { rules: { length: { unit: "tracks", value: 80 }, decades: [1990, 2000] }, mode: "balanced" };
    expect(objectChanges(before, after)).toEqual({ rules: { length: { value: 80 }, decades: [1990, 2000] } });
    expect(applyChanges(before, objectChanges(before, after))).toEqual(after);
    expect(changedPaths(before, after)).toEqual(["rules.decades", "rules.length.value"]);
  });

  it("never sends the cover or the modules, which save on their own", () => {
    const blend = blendDetail();
    const base = draftOf(blend);
    const draft = { ...base, name: "New name", settings: { ...base.settings, artwork: { ...base.settings.artwork, layout: "gradient" as const }, rules: { ...base.settings.rules, extensions: [{ module_id: "m", key: "k", config: {} }] } } };
    expect(draftChanges(base, draft)).toEqual({ name: "New name" });
    expect(hasChanges(base, base)).toBe(false);
    expect(hasChanges(base, { ...base, paused: true })).toBe(true);
  });

  it("puts one's edits on top of what somebody else saved, and lists what they changed and what both changed", () => {
    const base = draftOf(blendDetail());
    const mine = { ...base, name: "Mine", settings: withRules({ familiarity: 40, artist_max: 5 }) };
    const theirs = { ...base, description: "Theirs", settings: withRules({ familiarity: 90 }, { artwork: { ...blendSettings.artwork, layout: "initials" } }) };
    const { draft, others, conflicts } = rebase(base, mine, theirs);
    expect(draft.name).toBe("Mine");
    expect(draft.description).toBe("Theirs");
    expect(draft.settings.rules.artist_max).toBe(5);
    expect(draft.settings.rules.familiarity).toBe(40); // mine stays in the draft; the person sees the conflict
    expect(draft.settings.artwork.layout).toBe("initials");
    expect(others).toEqual(["description", "settings.rules.familiarity"]); // the cover isn't news from here
    expect(conflicts).toEqual(["settings.rules.familiarity"]);
    expect(pathLabels(others)).toEqual(["Description", "Familiar or new"]);
  });

  it("names a changed field by its closest known part", () => {
    expect(pathLabel("settings.rules.length.value")).toBe("Length");
    expect(pathLabel("settings.voting.threshold.unit")).toBe("Voting");
    expect(pathLabel("something.else")).toBe("something.else");
  });

  it("puts the server's field errors under the draft's paths", () => {
    expect(draftErrors({ "rules.length.value": "Too long.", name: "Needed.", "voting.open_days": "x" })).toEqual({ "settings.rules.length.value": "Too long.", name: "Needed.", "settings.voting.open_days": "x" });
  });
});

describe("checks before asking the server", () => {
  it("accepts the defaults", () => {
    expect(settingsProblems(blendSettings, LIMITS)).toEqual({});
  });

  it("knows the ranges, the server's limit on tracks and what goes together", () => {
    const problems = settingsProblems(
      withRules(
        { length: { unit: "tracks", value: 300 }, turnover: { min: 80, max: 20 }, sound: { energy_min: null, danceability_min: 101, bpm_min: 150, bpm_max: 100 }, nostalgia: { from_year: 2010, to_year: 2000 }, allow_unfamiliar: false, artist_max: Number.NaN },
        { mode: "discovery", voting: { ...blendSettings.voting, rule: "threshold", threshold: { unit: "votes", value: 20 } } },
      ),
      LIMITS,
    );
    expect(Object.keys(problems).sort()).toEqual(
      [
        "settings.rules.length.value",
        "settings.rules.artist_max",
        "settings.rules.turnover.min",
        "settings.rules.sound.danceability_min",
        "settings.rules.sound.bpm_min",
        "settings.rules.nostalgia.from_year",
        "settings.rules.allow_unfamiliar",
        "settings.voting.threshold.value",
      ].sort(),
    );
    expect(problems["settings.rules.length.value"]).toBe("Enter a whole number from 10 to 200.");
    expect(settingsProblems(withRules({ length: { unit: "minutes", value: 20 } }), LIMITS)["settings.rules.length.value"]).toBe("Enter a whole number from 30 to 1,440.");
  });

  it("wants a source for a custom mix", () => {
    const pools = Object.fromEntries(Object.keys(blendSettings.rules.pools).map((k) => [k, 0]));
    expect(settingsProblems(withRules({ pools }, { mode: "custom" }), LIMITS)).toEqual({ "settings.rules.pools": "Choose at least one source for the tracks." });
  });
});

import { describe, expect, it } from "vitest";
import { createBody, draftProblems, isoToLocal, localToIso, newDraft, peopleHint, stepOf, typeSummary, withType } from "./create";
import { blendSettings } from "./fixtures";
import type { BlendOptions, BlendPreferences } from "./types";

const word = (id: string, label: string) => ({ id, label, description: "" });
const SWITCH_IDS = Object.keys(blendSettings.sharing_request);

const OPTIONS = {
  types: [
    { ...word("group", "Group"), min_participants: 3, max_participants: null, defaults: blendSettings },
    { ...word("duo", "Duo"), min_participants: 2, max_participants: 2, defaults: blendSettings },
    { ...word("family", "Family"), min_participants: 2, max_participants: null, defaults: { ...blendSettings, rules: { ...blendSettings.rules, content: { ...blendSettings.rules.content, explicit: "clean_only" } } } },
    { ...word("genre", "Genre"), min_participants: 2, max_participants: null, defaults: blendSettings },
    { ...word("temporary", "Temporary"), min_participants: 2, max_participants: null, defaults: { ...blendSettings, refresh: { ...blendSettings.refresh, cadence: "daily" } } },
  ],
  modes: [word("balanced", "Balanced")],
  cadences: [word("weekly", "Every week"), word("daily", "Every day")],
  veto_rules: [word("none", "No vetoes")],
  switches: SWITCH_IDS.map((id) => ({ ...word(id, id), default: id !== "modules" && id !== "private_sessions" })),
  limits: { max_participants: 12, max_tracks: 500, invitation_max_days: 14, allow_links: true },
  timezone: "Europe/Berlin",
} as unknown as BlendOptions;

const prefs = (sharing: Record<string, boolean>): BlendPreferences => ({ allow_invites: true, sharing, notify: {}, quiet_hours: { enabled: false, start: "22:00", end: "08:00" }, modules: [] });

describe("a new Blend's draft", () => {
  it("starts as a Group with the server's time zone, and my switches as joining would start them", () => {
    const draft = newDraft(OPTIONS, prefs({ ...Object.fromEntries(SWITCH_IDS.map((id) => [id, true])), history: false }));
    expect(draft.type).toBe("group");
    expect(draft.timezone).toBe("Europe/Berlin");
    expect(draft.choices.sharing.artists).toBe(true);
    expect(draft.choices.sharing.history).toBe(false); // my own default is off
    expect(draft.choices.sharing.modules).toBe(false); // the Blend doesn't ask for it
    expect(Object.keys(draft.choices.sharing).sort()).toEqual([...SWITCH_IDS].sort());
    expect(draft.link.hours).toBe(168);
    expect(newDraft(OPTIONS, null, "duo").type).toBe("duo");
  });

  it("keeps changed rules when the type changes, and the people a Duo has room for", () => {
    let draft = newDraft(OPTIONS, null);
    draft = { ...draft, settings: { ...draft.settings, rules: { ...draft.settings.rules, artist_max: 7 } } };
    draft = { ...draft, people: [{ person: { id: "u1", username: "ben", name: "Ben" }, role: "participant" }, { person: { id: "u2", username: "cy", name: "Cy" }, role: "participant" }] };
    const family = withType(draft, OPTIONS, "family");
    expect(family.settings.rules.artist_max).toBe(7);
    expect(family.settings.rules.content.explicit).toBe("clean_only");
    expect(withType(draft, OPTIONS, "duo").people.map((c) => c.person.name)).toEqual(["Ben"]);
  });

  it("sends settings only where they differ from the type's, and every switch", () => {
    let draft = newDraft(OPTIONS, null, "temporary");
    draft = { ...draft, name: "  Weekend ", ends: "2030-05-01T18:00", settings: { ...draft.settings, rules: { ...draft.settings.rules, familiarity: 40 } } };
    const body = createBody(draft, OPTIONS);
    expect(body.name).toBe("Weekend");
    expect(body.settings).toEqual({ rules: { familiarity: 40 } });
    expect(body.expires_at).toBe(new Date("2030-05-01T18:00").toISOString());
    expect(Object.keys(body.choices.sharing).sort()).toEqual([...SWITCH_IDS].sort());
  });

  it("goes between datetime-local values and ISO times", () => {
    expect(localToIso("")).toBeNull();
    expect(localToIso("not a time")).toBeNull();
    const iso = localToIso("2030-01-02T03:04") as string;
    expect(isoToLocal(iso)).toBe("2030-01-02T03:04");
    expect(isoToLocal(null)).toBe("");
  });
});

describe("what's checked, and where", () => {
  it("finds the step of a refused field", () => {
    expect(stepOf("name")).toBe("type");
    expect(stepOf("expires_at")).toBe("type");
    expect(stepOf("choices.sharing")).toBe("share");
    expect(stepOf("rules.length.value")).toBe("rules");
  });

  it("asks for a name, an end for a Temporary Blend, a genre for a Genre Blend and room in a Duo", () => {
    const now = new Date("2026-12-17T12:00:00Z");
    expect(draftProblems(newDraft(OPTIONS, null), OPTIONS, now)).toEqual({ type: { name: "Give the Blend a name." } });
    expect(draftProblems({ ...newDraft(OPTIONS, null, "temporary"), name: "x" }, OPTIONS, now).type).toEqual({ expires_at: "Choose when this Blend ends." });
    expect(draftProblems({ ...newDraft(OPTIONS, null), name: "x", ends: "2020-01-01T00:00" }, OPTIONS, now).type).toEqual({ expires_at: "Choose an end in the future." });
    expect(draftProblems({ ...newDraft(OPTIONS, null, "genre"), name: "x" }, OPTIONS, now).rules).toEqual({ "settings.rules.content.genres.include": "Choose at least one genre for a Genre Blend." });
    const two = [1, 2].map((n) => ({ person: { id: `u${n}`, username: `u${n}`, name: `U${n}` }, role: "participant" as const }));
    expect(draftProblems({ ...newDraft(OPTIONS, null, "duo"), name: "x", people: two }, OPTIONS, now).people).toEqual({ people: "A Duo Blend is for 2 people: invite one person." });
  });

  it("says when a type works best with more people", () => {
    const draft = newDraft(OPTIONS, null);
    expect(peopleHint(draft, OPTIONS)).toBe("A Group Blend works best with 3 people or more. You can start it now and invite 2 more people later.");
    expect(peopleHint({ ...draft, link: { ...draft.link, make: true }, people: [{ person: { id: "u", username: "u", name: "U" }, role: "participant" }] }, OPTIONS)).toBeNull();
  });

  it("says what a type sets", () => {
    expect(typeSummary(OPTIONS, "duo")).toEqual(["For 2 people"]);
    expect(typeSummary(OPTIONS, "family")).toEqual(["Clean music only"]);
    expect(typeSummary(OPTIONS, "temporary")).toEqual(["New playlist: every day", "Needs an end date"]);
  });
});

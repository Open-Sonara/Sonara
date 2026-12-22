import { describe, expect, it } from "vitest";
import { vizPreset } from "../fixtures";
import { actionProblem, cleanAction, conditionProblem, countNodes, newCondition, ruleExamples, ruleProblem, withOp } from "./rules";
import type { GalleryPreset, RuleField } from "./types";

const field = (over: Partial<RuleField>): RuleField => ({ field: "x", label: "X", help: "", kind: "things", ops: ["is", "is_not"], needs_song: true, of: null, unit: null, min: null, max: null, choices: null, ...over });
const FIELDS: RuleField[] = [
  field({ field: "genre", label: "Genre", of: "genre" }),
  field({ field: "version", label: "Kind of version", kind: "choices", choices: [{ value: "nightcore", label: "Nightcore" }, { value: "sped_up", label: "Sped up" }] }),
  field({ field: "bpm", label: "Tempo", kind: "number", ops: ["at_least", "at_most", "between"], unit: "BPM", min: 20, max: 400 }),
  field({ field: "energy", label: "Energy", kind: "number", ops: ["at_least", "at_most", "between"], min: 0, max: 1 }),
  field({ field: "has_video", label: "Has a music video", kind: "yes_no", ops: ["is"] }),
  field({ field: "time", label: "Time of day", kind: "time", ops: ["between"], needs_song: false }),
];
const LIMITS = { rules: 200, conditions: 3, depth: 2, values: 2 };
const f = (id: string) => FIELDS.find((x) => x.field === id)!;
const preset = (over: Partial<GalleryPreset>) => vizPreset(over as never) as GalleryPreset;

describe("conditions", () => {
  it("start with a value of their kind", () => {
    expect(newCondition(f("genre"))).toEqual({ field: "genre", op: "is", value: [] });
    expect(newCondition(f("bpm"))).toEqual({ field: "bpm", op: "at_least", value: 120 });
    expect(newCondition(f("energy"))).toEqual({ field: "energy", op: "at_least", value: 0.5 });
    expect(newCondition(f("has_video"))).toEqual({ field: "has_video", op: "is", value: true });
    expect(newCondition(f("time"))).toEqual({ field: "time", op: "between", value: ["22:00", "06:00"] });
  });

  it("keep their number when the comparison changes", () => {
    const between = withOp({ field: "bpm", op: "at_least", value: 120 }, "between", f("bpm"));
    expect(between.value).toEqual([120, 140]);
    expect(withOp(between, "at_most", f("bpm")).value).toBe(120);
    expect(withOp({ field: "genre", op: "is", value: ["g"] }, "is_not", f("genre"))).toEqual({ field: "genre", op: "is_not", value: ["g"] });
  });

  it("say in words what keeps them from being saved", () => {
    expect(conditionProblem({ field: "genre", op: "is", value: [] }, f("genre"), LIMITS)).toBe("Choose at least one: genre.");
    expect(conditionProblem({ field: "genre", op: "is", value: ["a", "b", "c"] }, f("genre"), LIMITS)).toBe("At most 2.");
    expect(conditionProblem({ field: "bpm", op: "at_least", value: 500 }, f("bpm"), LIMITS)).toBe("Between 20 and 400.");
    expect(conditionProblem({ field: "bpm", op: "between", value: [150, 100] }, f("bpm"), LIMITS)).toBe("The first number is the smaller one.");
    expect(conditionProblem({ field: "bpm", op: "at_least", value: Number.NaN }, f("bpm"), LIMITS)).toBe("Give a number.");
    expect(conditionProblem({ field: "time", op: "between", value: ["25:00", "06:00"] }, f("time"), LIMITS)).toMatch(/Give two times/);
    expect(conditionProblem({ field: "time", op: "between", value: ["22:00", "06:00"] }, f("time"), LIMITS)).toBeNull();
    expect(conditionProblem({ field: "gone", op: "is", value: [] }, undefined, LIMITS)).toMatch(/take it out/);
  });
});

describe("a whole rule", () => {
  it("counts conditions and groups, and keeps to the limits", () => {
    const conditions = { all: [{ field: "has_video", op: "is" as const, value: true }, { any: [{ field: "has_video", op: "is" as const, value: false }] }] };
    expect(countNodes(conditions)).toBe(3);
    expect(ruleProblem({ conditions, action: { mode: "video" } }, FIELDS, LIMITS)).toBeNull();
    expect(ruleProblem({ conditions: { all: [...conditions.all, { field: "has_video", op: "is", value: true }] }, action: { mode: "video" } }, FIELDS, LIMITS)).toBe("At most 3 conditions in a rule.");
    expect(ruleProblem({ conditions: { all: [{ any: [{ all: [{ field: "has_video", op: "is", value: true }] }] }] }, action: { mode: "video" } }, FIELDS, LIMITS)).toBe("Groups go at most 2 deep.");
    expect(ruleProblem({ conditions: { all: [{ any: [] }] }, action: { mode: "video" } }, FIELDS, LIMITS)).toMatch(/A group is empty/);
  });

  it("needs to change something, and sends only what it changes", () => {
    expect(actionProblem({})).toMatch(/Say what it changes/);
    expect(actionProblem({ palette: "custom", colors: ["#000000"] })).toMatch(/2 to 6/);
    expect(actionProblem({ intensity: 0 })).toBeNull();
    expect(cleanAction({ preset: "builtin:aurora", collection: "c", palette: null, intensity: 0.333, brightness: null, mode: null })).toEqual({ preset: "builtin:aurora", intensity: 0.33 });
    expect(cleanAction({ palette: "custom", colors: ["#000000", "#ffffff"] })).toEqual({ palette: "custom", colors: ["#000000", "#ffffff"] });
  });
});

describe("ready-made examples", () => {
  const presets = [
    preset({ ref: "builtin:calm", motion: "low" }),
    preset({ ref: "builtin:fast", motion: "high" }),
    preset({ ref: "builtin:flashy", motion: "high", flashing: "strong" }),
    preset({ ref: "builtin:words", motion: "high", requirements: { groups: ["text"] } }),
  ];

  it("are made from the fields there are, the library's genres and how presets move", () => {
    const examples = ruleExamples({ fields: FIELDS, presets, genres: [{ value: "g-metal", label: "Heavy Metal" }] });
    expect(examples.map((e) => e.key)).toEqual(["metal", "ambient", "nightcore", "evening", "video"]);
    const [metal, ambient, nightcore, evening, video] = examples;
    expect(metal.rule).toEqual({ name: "Metal", conditions: { all: [{ field: "genre", op: "is", value: ["g-metal"] }] }, action: { preset: "builtin:fast", intensity: 1 } });
    expect(metal.missing).toBeNull();
    expect(ambient.rule.conditions).toEqual({ all: [{ field: "genre", op: "is", value: [] }] });
    expect(ambient.missing).toMatch(/no genre called Ambient/);
    expect(ambient.rule.action.preset).toBe("builtin:calm");
    expect(nightcore.rule.conditions).toEqual({ all: [{ field: "version", op: "is", value: ["nightcore", "sped_up"] }] });
    expect(evening.rule.action).toEqual({ preset: "builtin:calm", brightness: 0.6 });
    expect(video.rule.action).toEqual({ mode: "video" });
  });

  it("leave out what this server can't ask, and presets that don't fit", () => {
    const examples = ruleExamples({ fields: [f("has_video")], presets: [preset({ motion: "medium" })], genres: [] });
    expect(examples.map((e) => e.key)).toEqual(["video"]);
    const noCalm = ruleExamples({ fields: [f("time")], presets: [preset({ motion: "high" })], genres: [] });
    expect(noCalm[0].rule.action).toEqual({ brightness: 0.6 });
  });
});

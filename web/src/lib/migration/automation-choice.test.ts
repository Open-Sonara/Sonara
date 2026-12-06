import { describe, expect, it } from "vitest";
import { automationModes, policyBody, selectableWorkflows, startingPolicy } from "./automation-choice";

const ME = "0193a2b4-0000-7000-8000-000000000001";
const OTHER = "0193a2b4-0000-7000-8000-000000000002";
const MINE = { id: "0193a2b4-0000-7000-8000-0000000000f1", name: "Tag new imports", owner: { id: ME } };
const THEIRS = { id: "0193a2b4-0000-7000-8000-0000000000f2", name: "Their workflow", owner: { id: OTHER } };
const SYSTEM = { id: "0193a2b4-0000-7000-8000-0000000000f3", name: "Server workflow", owner: null };

describe("automation choice", () => {
  it("offers letting everything react only when approving, and only to administrators", () => {
    expect(automationModes({ canManage: false, atApproval: false, workflows: 0 })).toEqual(["suppress", "defer"]);
    expect(automationModes({ canManage: false, atApproval: true, workflows: 0 })).toEqual(["suppress", "defer"]);
    expect(automationModes({ canManage: true, atApproval: false, workflows: 2 })).toEqual(["suppress", "defer", "allow_selected"]);
    expect(automationModes({ canManage: true, atApproval: true, workflows: 0 })).toEqual(["suppress", "defer", "allow_all"]);
    // a plan that already names workflows keeps the choice, even before the list arrives
    expect(automationModes({ canManage: false, atApproval: false, workflows: 0, current: "allow_selected" })).toContain("allow_selected");
  });

  it("lists your own workflows, or every one with migration.manage", () => {
    expect(selectableWorkflows([MINE, THEIRS, SYSTEM], ME, false)).toEqual([{ id: MINE.id, name: MINE.name }]);
    expect(selectableWorkflows([MINE, THEIRS, SYSTEM], ME, true).map((w) => w.name)).toEqual(["Tag new imports", "Their workflow", "Server workflow"]);
    expect(selectableWorkflows([MINE], null, false)).toEqual([]);
  });

  it("starts from the plan's policy only when it can be chosen", () => {
    expect(startingPolicy({ mode: "defer" }, ["suppress", "defer"])).toEqual({ mode: "defer" });
    expect(startingPolicy({ mode: "allow_all" }, ["suppress", "defer", "allow_selected"])).toEqual({ mode: "suppress" });
    expect(startingPolicy({ mode: "allow_selected", workflow_ids: [MINE.id] }, ["suppress", "defer", "allow_selected"])).toEqual({ mode: "allow_selected", workflow_ids: [MINE.id] });
    expect(startingPolicy({}, ["suppress", "defer"])).toEqual({ mode: "suppress" });
    expect(startingPolicy(null, ["suppress", "defer"])).toEqual({ mode: "suppress" });
  });

  it("sends workflow ids only with allow_selected, and nothing until one is chosen", () => {
    expect(policyBody({ mode: "defer", workflow_ids: [MINE.id] })).toEqual({ mode: "defer" });
    expect(policyBody({ mode: "allow_selected", workflow_ids: [] })).toBeNull();
    expect(policyBody({ mode: "allow_selected", workflow_ids: [MINE.id] })).toEqual({ mode: "allow_selected", workflow_ids: [MINE.id] });
    expect(policyBody({ mode: "allow_all" })).toEqual({ mode: "allow_all" });
  });
});

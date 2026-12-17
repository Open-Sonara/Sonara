import { describe, expect, it } from "vitest";
import { ballotMap, canChooseAnonymous, dayText, neededText, notesMap, stateText, suggestionStatusText, totalsText, untilText, type Ballot, type VoteRule } from "./votes";

const totals = { likes: 0, loves: 0, dislikes: 0, skips: 0, more: 0, less: 0, vetoes: 0, approvals: 0, rejections: 0, eligible: 4 };
const you = { reaction: null, steer: null, veto: null, approval: null, anonymous: false, pending: false };
const ballot = (over: Partial<Ballot> = {}): Ballot => ({ key: "t:1", state: "open", votable: true, closes_at: null, totals, you, named: [], ...over });
const rule = (over: Partial<VoteRule> = {}): VoteRule => ({
  enabled: true,
  rule: "majority",
  applies_to: "suggestions",
  open_days: 7,
  eligible: 4,
  needed: 3,
  can_react: true,
  can_veto: false,
  can_approve: true,
  anonymous: { allowed: true, always: false, note: null },
  ...over,
});

describe("votes in words", () => {
  it("counts totals without saying who", () => {
    expect(totalsText({ ...totals, likes: 2, loves: 1, dislikes: 1, vetoes: 2, more: 1 })).toBe("1 love, 2 likes, 1 dislike, 1 ask for more like it, 2 vetoes");
    expect(totalsText(totals)).toBe("");
  });

  it("says how many more approvals decide, and only while voting is open", () => {
    expect(neededText(ballot({ totals: { ...totals, approvals: 1 } }), rule())).toBe("2 more approvals are needed.");
    expect(neededText(ballot({ totals: { ...totals, approvals: 2 } }), rule())).toBe("1 more approval is needed.");
    expect(neededText(ballot({ state: "approved", totals: { ...totals, approvals: 3 } }), rule())).toBeNull();
    expect(neededText(ballot(), rule({ rule: "host", needed: 1 }))).toBe("The host decides.");
    expect(neededText(ballot({ votable: false }), rule())).toBeNull();
    expect(neededText(ballot(), rule({ enabled: false }))).toBeNull();
  });

  it("counts votes against under a threshold, never naming a veto", () => {
    const threshold = rule({ rule: "threshold", needed: 3 });
    expect(neededText(ballot({ state: "none", totals: { ...totals, vetoes: 1, dislikes: 1 } }), threshold)).toBe("1 more vote against would take it out.");
    expect(neededText(ballot({ state: "none" }), threshold)).toBeNull();
    expect(neededText(ballot({ state: "vetoed", totals: { ...totals, vetoes: 3 } }), threshold)).toBeNull();
  });

  it("names states, suggestion outcomes and days", () => {
    expect(stateText("vetoed")).toMatch(/left out/);
    expect(stateText("none")).toBeNull();
    expect(suggestionStatusText("rejected")).toBe("Turned down");
    expect(suggestionStatusText("expired")).toBe("Nobody decided in time");
    expect(dayText("2027-03-03")).toBe("Mar 3, 2027");
    expect(untilText("2027-03-03")).toBe("Until Mar 3, 2027");
    expect(untilText(null)).toBe("Always");
  });

  it("offers voting without a name only where it's a choice", () => {
    expect(canChooseAnonymous(rule())).toBe(true);
    expect(canChooseAnonymous(rule({ anonymous: { allowed: true, always: true, note: null } }))).toBe(false);
    expect(canChooseAnonymous(rule({ anonymous: { allowed: false, always: false, note: null } }))).toBe(false);
  });

  it("joins ballots and notes by key", () => {
    expect(ballotMap({ rule: rule(), items: [ballot({ key: "t:9" })], hidden: 0 }).get("t:9")?.state).toBe("open");
    expect(ballotMap(undefined).size).toBe(0);
    expect(notesMap({ items: [{ key: "t:1", notes: [{ text: "Yes", by: null, yours: true, created_at: "2026-12-01T00:00:00Z" }] }] }).get("t:1")).toHaveLength(1);
  });
});

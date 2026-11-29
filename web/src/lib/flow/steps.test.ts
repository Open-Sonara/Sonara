import { describe, expect, it } from "vitest";
import { manualTriggerEntity } from "./manual";
import { hasOutput, itemLabel, simulatedText, stepTiming, wouldSentence } from "./steps";
import { EMPTY_GRAPH, type FlowGraph, type FlowNode, type FlowStep } from "./types";

const step = (overrides: Partial<FlowStep> = {}): FlowStep => ({
  id: "s1",
  node_id: "n2",
  node_type: "action.playlist.add_track",
  label: "Add to Gym",
  state: "completed",
  attempt: 1,
  item_index: null,
  started_at: "2026-11-29T10:00:00Z",
  finished_at: "2026-11-29T10:00:01Z",
  duration_ms: 1000,
  output: null,
  error: null,
  simulated: false,
  wake_at: null,
  expires_at: null,
  ...overrides,
});

const node = (type: string, config: Record<string, unknown> = {}, disabled = false): FlowNode => ({ id: type, type, label: null, position: { x: 0, y: 0 }, config, group: null, disabled });
const graph = (...nodes: FlowNode[]): FlowGraph => ({ ...EMPTY_GRAPH, nodes });

describe("steps", () => {
  it("shows what a simulated action would have done", () => {
    expect(simulatedText(step({ simulated: true, output: { simulated: true, would: "Add 'Song' to 'Gym'" } }))).toBe("Add 'Song' to 'Gym'");
    expect(simulatedText(step({ simulated: true, output: { simulated: true } }))).toBeNull();
    expect(simulatedText(step({ simulated: false, output: { would: "x" } }))).toBeNull();
    expect(wouldSentence("Add 'Song' to 'Gym'")).toBe("add 'Song' to 'Gym'");
    expect(wouldSentence("would send a Discord message")).toBe("send a Discord message");
    expect(wouldSentence("MP3 copy made")).toBe("MP3 copy made");
  });

  it("reads when a waiting step wakes or gives up from wake_at and expires_at", () => {
    expect(stepTiming(step({ state: "waiting", node_type: "logic.wait", wake_at: "2026-11-29T11:00:00Z" }))).toEqual({ wakes: "2026-11-29T11:00:00Z", expires: null });
    expect(stepTiming(step({ state: "waiting", node_type: "logic.wait_until", wake_at: "2026-11-29T10:05:00Z", expires_at: "2026-11-30T10:00:00Z" }))).toEqual({
      wakes: "2026-11-29T10:05:00Z",
      expires: "2026-11-30T10:00:00Z",
    });
    // An approval wakes when it expires: only the expiry is shown.
    expect(stepTiming(step({ state: "waiting", node_type: "logic.approval", wake_at: "2026-12-01T00:00:00Z", expires_at: "2026-12-01T00:00:00Z" }))).toEqual({ wakes: null, expires: "2026-12-01T00:00:00Z" });
    expect(stepTiming(step({ state: "waiting", wake_at: "not a date" }))).toBeNull();
    expect(stepTiming(step({ state: "completed", wake_at: "2026-11-29T11:00:00Z" }))).toBeNull();
  });

  it("counts For Each items from one and hides empty outputs", () => {
    expect(itemLabel(0)).toBe("Item 1");
    expect(itemLabel(null)).toBeNull();
    expect(hasOutput(null)).toBe(false);
    expect(hasOutput({})).toBe(false);
    expect(hasOutput([])).toBe(false);
    expect(hasOutput({ added: true })).toBe(true);
    expect(hasOutput(0)).toBe(true);
  });
});

describe("manual triggers", () => {
  it("reads what the manual trigger works on", () => {
    expect(manualTriggerEntity(graph(node("trigger.manual", { entity: "track" })))).toBe("track");
    expect(manualTriggerEntity(graph(node("trigger.manual", { entity: "none" })))).toBe("none");
    expect(manualTriggerEntity(graph(node("trigger.manual")))).toBe("none");
    expect(manualTriggerEntity(graph(node("trigger.track.imported")))).toBeNull();
    expect(manualTriggerEntity(graph(node("trigger.manual", { entity: "album" }, true)))).toBeNull();
    expect(manualTriggerEntity(null)).toBeNull();
  });
});

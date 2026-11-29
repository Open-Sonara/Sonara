import { describe, expect, it } from "vitest";
import { indexCatalog } from "./graph";
import { CATALOG, graphOf, node } from "./test-catalog";
import { applyCompletion, availableVariables, completionContext, filterInsertText, filterSuggestions, formatPath, insideForEach } from "./variables";

const index = indexCatalog(CATALOG);

const graph = () =>
  graphOf(
    [
      node("t", "trigger.track.imported"),
      node("add", "action.playlist.add_track", { label: "Add to Gym" }),
      node("set", "variable.set", { config: { name: "count", value: "1" } }),
      node("loop", "logic.foreach"),
      node("each", "action.notify.in_app"),
      node("after", "action.notify.in_app"),
      node("side", "action.playlist.add_track"),
    ],
    [
      ["t", "out", "add"],
      ["add", "out", "set"],
      ["set", "out", "loop"],
      ["loop", "item", "each"],
      ["loop", "done", "after"],
      ["t", "out", "side"],
    ],
    { variables: [{ name: "target", type: "text", value: "", description: "Where to add" }] },
  );

describe("availableVariables", () => {
  it("offers trigger output, upstream nodes only, variables and globals", () => {
    const paths = availableVariables(graph(), index, "each", CATALOG).map((v) => v.path);
    expect(paths).toContain("trigger.track.title");
    expect(paths).toContain("nodes.add.added");
    expect(paths).toContain("nodes.loop.results");
    expect(paths).not.toContain("nodes.side.added"); // a parallel branch, not upstream
    expect(paths).not.toContain("nodes.each"); // itself
    expect(paths).toContain("vars.target");
    expect(paths).toContain("vars.count");
    expect(paths).toContain("execution.workflow.name");
    expect(paths).toContain("user.username");
    expect(paths).toContain("now");
    expect(paths).toContain("system.free_bytes");
  });

  it("offers item and index only inside a For Each item path", () => {
    expect(availableVariables(graph(), index, "each", CATALOG).map((v) => v.path)).toEqual(expect.arrayContaining(["item", "index"]));
    expect(availableVariables(graph(), index, "after", CATALOG).map((v) => v.path)).not.toContain("item");
    expect(insideForEach(graph(), "each")).toBe(true);
    expect(insideForEach(graph(), "after")).toBe(false);
  });

  it("doesn't offer variables set downstream", () => {
    expect(availableVariables(graph(), index, "add", CATALOG).map((v) => v.path)).not.toContain("vars.count");
  });

  it("labels and types suggestions", () => {
    const added = availableVariables(graph(), index, "each", CATALOG).find((v) => v.path === "nodes.add.added");
    expect(added).toMatchObject({ type: "boolean", label: "Add to Gym: Added", group: "Earlier steps" });
  });

  it("quotes path segments that aren't plain names", () => {
    expect(formatPath(["nodes", "my-node", "added"])).toBe('nodes["my-node"].added');
    expect(formatPath(["trigger", "track", "title"])).toBe("trigger.track.title");
  });
});

describe("expression autocomplete", () => {
  it("finds the open expression at the caret", () => {
    expect(completionContext("Hello {{ tr", 11)).toEqual({ mode: "variable", query: "tr", from: 9, to: 11, closed: false });
    expect(completionContext("Hello {{tr}} x", 10)).toEqual({ mode: "variable", query: "tr", from: 8, to: 10, closed: true });
    expect(completionContext("{{ name | lo", 12)).toEqual({ mode: "filter", query: "lo", from: 10, to: 12, closed: false });
    expect(completionContext("{{ a }} done", 12)).toBeNull();
    expect(completionContext("no braces", 3)).toBeNull();
  });

  it("inserts the right syntax", () => {
    const text = "Hi {{";
    const ctx = completionContext(text, text.length)!;
    expect(applyCompletion(text, ctx, "trigger.track.title")).toEqual({ text: "Hi {{ trigger.track.title }}", caret: 28 });

    const closed = "Hi {{tr}}!";
    const c2 = completionContext(closed, 7)!;
    expect(applyCompletion(closed, c2, "trigger.track.title").text).toBe("Hi {{ trigger.track.title }}!");

    const filter = "{{ name |";
    const c3 = completionContext(filter, filter.length)!;
    expect(applyCompletion(filter, c3, filterInsertText("default")).text).toBe("{{ name | default('fallback') }}");
    expect(filterInsertText("lower")).toBe("lower");
  });

  it("ranks prefix matches first", () => {
    const list = availableVariables(graph(), index, "each", CATALOG);
    const hits = filterSuggestions(list, "track");
    expect(hits[0].path.startsWith("track")).toBe(false); // no path starts with "track"…
    expect(hits.map((h) => h.path)).toContain("trigger.track.title"); // …but contains it
    expect(filterSuggestions(list, "vars")[0].path).toBe("vars.target");
  });
});

import { describe, expect, it } from "vitest";
import { canRedo, canUndo, commit, createHistory, redo, replacePresent, undo } from "./history";

describe("history", () => {
  it("undoes and redoes commits", () => {
    let h = createHistory("a");
    h = commit(h, "b");
    h = commit(h, "c");
    expect(h.present).toBe("c");
    h = undo(h);
    expect(h.present).toBe("b");
    expect(canRedo(h)).toBe(true);
    h = undo(h);
    expect(h.present).toBe("a");
    expect(canUndo(h)).toBe(false);
    expect(undo(h)).toBe(h);
    h = redo(redo(h));
    expect(h.present).toBe("c");
    expect(redo(h)).toBe(h);
  });

  it("drops the redo stack on a new commit", () => {
    let h = commit(commit(createHistory(1), 2), 3);
    h = undo(h);
    h = commit(h, 4);
    expect(h.future).toEqual([]);
    expect(undo(h).present).toBe(2);
  });

  it("merges typing into one step: same key within the window", () => {
    let h = createHistory("");
    h = commit(h, "H", { key: "msg", now: 1000 });
    h = commit(h, "He", { key: "msg", now: 1300 });
    h = commit(h, "Hel", { key: "msg", now: 1900 });
    expect(h.past).toEqual([""]);
    h = commit(h, "Hel!", { key: "msg", now: 5000 }); // a pause starts a new step
    expect(h.past).toEqual(["", "Hel"]);
    h = commit(h, "Hel!?", { key: "other", now: 5100 }); // another field too
    expect(h.past).toEqual(["", "Hel", "Hel!"]);
    expect(undo(undo(h)).present).toBe("Hel");
  });

  it("doesn't merge after an undo", () => {
    let h = commit(createHistory("a"), "ab", { key: "k", now: 0 });
    h = undo(h);
    h = commit(h, "ac", { key: "k", now: 10 });
    expect(h.past).toEqual(["a"]);
  });

  it("replaces the present without a step (rest of a drag) and ignores no-op commits", () => {
    let h = commit(createHistory({ x: 0 }), { x: 1 });
    h = replacePresent(h, { x: 2 });
    h = replacePresent(h, { x: 3 });
    expect(h.past).toEqual([{ x: 0 }]);
    expect(undo(h).present).toEqual({ x: 0 });
    expect(commit(h, h.present)).toBe(h);
  });

  it("keeps at most `limit` steps", () => {
    let h = createHistory(0);
    for (let i = 1; i <= 10; i++) h = commit(h, i, { limit: 3 });
    expect(h.past).toEqual([7, 8, 9]);
  });
});

import { describe, expect, it } from "vitest";
import { explainPathError } from "./library-roots-manager";

describe("explainPathError", () => {
  it("explains overlapping library folders and how to add a separate one", () => {
    const text = explainPathError("overlaps an existing library root");
    expect(text).toContain("can’t overlap");
    expect(text).toContain("SONARA_LIBRARY_BASES");
  });

  it("leaves other messages alone", () => {
    expect(explainPathError("path is not inside an allowed location")).toBe("path is not inside an allowed location");
  });
});

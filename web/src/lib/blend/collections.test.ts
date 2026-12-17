import { describe, expect, it } from "vitest";
import { limitedByText, statsText } from "./collections";

describe("a Blend's collections in words", () => {
  it("counts what a collection holds and misses", () => {
    expect(statsText({ eligible: 12, owned: 9, missing: 3 })).toBe("12 recordings · 9 in the library · 3 missing");
    expect(statsText({ eligible: 1, owned: 1, missing: 0 })).toBe("1 recording · 1 in the library");
    expect(statsText({})).toBeNull();
  });

  it("says why the watchlist does less than its owner chose", () => {
    expect(limitedByText(null)).toBeNull();
    expect(limitedByText("permissions")).toMatch(/permissions/);
    expect(limitedByText("something new")).toMatch(/allows less/);
  });
});

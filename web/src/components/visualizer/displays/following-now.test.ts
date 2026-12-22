import { describe, expect, it } from "vitest";
import { followingWords } from "./following-now";

describe("what follows your music", () => {
  it("is said in words, or not at all", () => {
    expect(followingWords([])).toBeNull();
    expect(followingWords([{ role: "display" }])).toBe("A screen");
    expect(followingWords([{ role: "overlay" }])).toBe("An overlay in a stream");
    expect(followingWords([{ role: "display" }, { role: "display" }, { role: "overlay" }, { role: "reader" }])).toBe("2 screens, an overlay in a stream and a program with a key");
  });
});

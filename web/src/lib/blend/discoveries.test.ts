import { describe, expect, it } from "vitest";
import { blendItem } from "./fixtures";
import { likesText, requestDone, requestPlan, statusText, whereText, type Discovery } from "./discoveries";

const discovery = (over: Partial<Discovery> = {}): Discovery => ({
  ...blendItem(1),
  id: "d1",
  status: "new",
  source: { id: "library", label: "library" },
  first_shown_at: "2026-12-01T00:00:00Z",
  in_playlist: false,
  votes: { state: "none", likes: 0, dislikes: 0, eligible: 3 },
  saved: false,
  outside: null,
  ...over,
});

describe("discoveries in words", () => {
  it("says where a discovery is and where it's known", () => {
    expect(whereText(discovery())).toBe("In your library");
    const outside = discovery({
      availability: { code: "external", label: "Not in your library" },
      outside: { recording_id: "r", year: 2020, artwork_url: null, preview_url: null, links: [{ provider: "deezer", name: "Deezer", url: "https://example.org/1" }, { provider: "deezer", name: "Deezer", url: "https://example.org/2" }] },
    });
    expect(whereText(outside)).toBe("Not in your library · known to Deezer");
  });

  it("says before a request what happens under the person's own permissions", () => {
    expect(requestPlan({ permissions: ["acquisition.request"] }).label).toBe("Request it");
    expect(requestPlan({ permissions: [] })).toEqual({ label: "Put it on my wishlist", note: expect.stringMatching(/can’t request music/) });
    expect(requestDone({ state: "wishlist", id: null, message: null, status: "new" })).toBe("It’s on your wishlist.");
    expect(requestDone({ state: "requested", id: "x", message: "Requested from Deezer.", status: "requested" })).toBe("Requested from Deezer.");
  });

  it("counts likes without saying who", () => {
    expect(likesText({ state: "none", likes: 0, dislikes: 1, eligible: 3 })).toBeNull();
    expect(likesText({ state: "none", likes: 2, dislikes: 0, eligible: 3 })).toBe("2 people like it so far, of 3 who vote");
    expect(statusText("available")).toBe("Arrived");
  });
});

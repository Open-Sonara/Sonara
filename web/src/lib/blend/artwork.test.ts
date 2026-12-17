import { describe, expect, it } from "vitest";
import { coverText, previewUrl, uploadProblem } from "./artwork";

describe("a Blend's cover", () => {
  it("asks the server for a preview once, under the API's address", () => {
    const url = previewUrl("b1", { layout: "initials", show_title: false });
    expect(url).toMatch(/^\/api\/v1\/blends\/b1\/artwork\/preview\?/);
    expect(url.match(/\/api\/v1/g)).toHaveLength(1);
    expect(url).toContain("layout=initials");
    expect(url).toContain("show_title=false");
    const design = previewUrl("b1", { layout: "initials", design_id: "d1", show_title: true });
    expect(design).toContain("design_id=d1");
    expect(design).not.toContain("layout=");
  });

  it("checks a picture before it's sent", () => {
    expect(uploadProblem({ type: "image/png", size: 1000 })).toBeNull();
    expect(uploadProblem({ type: "image/svg+xml", size: 1000 })).toMatch(/JPEG, PNG/);
    expect(uploadProblem({ type: "image/jpeg", size: 21 * 1024 * 1024 })).toMatch(/20 MB/);
  });

  it("says what the cover is, in the server's words for layouts", () => {
    const layouts = [{ id: "initials" as const, label: "Initials", description: "The initials of the people in it." }];
    expect(coverText({ mode: "generated", layout: "initials", layouts, design: null })).toBe("Drawn by Sonara: initials. The initials of the people in it.");
    expect(coverText({ mode: "auto", layout: "mosaic", layouts, design: null })).toMatch(/mosaic of album covers/);
    expect(coverText({ mode: "template", layout: "mosaic", layouts, design: { name: "Neon", description: "" } })).toBe("Drawn by Sonara from the design “Neon”.");
  });
});

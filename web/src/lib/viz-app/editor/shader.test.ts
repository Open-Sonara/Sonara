import { afterEach, describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { PresetDocument } from "@/lib/visualizer/scene/types";
import { saveProblem, withCopiedAssets } from "@/components/visualizer/editor/use-save";
import { blankPreset } from "./blank";
import { addLayer, setValue } from "./edit";
import { dropDraft, readDraft, writeDraft } from "./draft";
import { codeLayers, codeWaits, dialectOf, indent, lineAt, newlyDeclared, offsetOfLine, planOf, referenceFor, withoutCode } from "./shader";

const OWN = `uniform float twist; // "Twist" 0..4 = 1
vec4 draw(vec2 uv) { return vec4(uv * twist, 0.0, 1.0); }`;
const TOY = `void mainImage(out vec4 fragColor, in vec2 fragCoord) { fragColor = vec4(iTime); }`;

function withCode(code = OWN): PresetDocument {
  const added = addLayer(blankPreset("Code"), "shader")!;
  return setValue(added.doc, `layers.${added.id}.params.code`, code);
}

describe("code of shader layers", () => {
  it("is recognised by kind", () => {
    expect(dialectOf(OWN)).toBe("sonara");
    expect(dialectOf(TOY)).toBe("shadertoy");
    expect(dialectOf("/*{ \"INPUTS\": [] }*/\nvoid main() {}")).toBe("isf");
    expect(dialectOf("anything", "milk")).toBe("milk");
  });

  it("starts values the code newly declares where the code says, and keeps the others", () => {
    const before = planOf(OWN);
    expect(before.params.map((p) => p.name)).toEqual(["twist"]);
    expect(newlyDeclared(before, before)).toEqual({});
    const after = planOf(`${OWN}\nuniform float glow; // "Glow" 0..1 = 0.5`.replace("vec4 draw", "\nvec4 draw"));
    const started = newlyDeclared(before, after);
    expect(Object.keys(started)).toEqual(["p2"]);
    expect(started.p2).toBeCloseTo(0.5);
  });

  it("has a reference of what the code can use, its own values first", () => {
    const groups = referenceFor("shader", planOf(OWN));
    expect(groups[0].title).toBe("Declared by the code");
    expect(groups[0].items.map((i) => i.name)).toContain("twist");
    expect(groups.some((g) => g.items.some((i) => i.name === "uTime"))).toBe(true);
  });

  it("waits for Run when it came from elsewhere, and the preview leaves it out until then", () => {
    const doc = withCode();
    expect(codeLayers(doc)).toEqual(["shader"]);
    expect(codeWaits(doc, { origin: "import", mine: true, builtin: false })).toBe(true);
    expect(codeWaits(doc, { origin: null, source_format: "isf", mine: true, builtin: false })).toBe(true);
    expect(codeWaits(doc, { origin: null, mine: false, builtin: false })).toBe(true);
    expect(codeWaits(doc, { origin: null, mine: true, builtin: false })).toBe(false);
    expect(codeWaits(doc, { origin: "import", mine: false, builtin: true })).toBe(false);
    expect(codeWaits(blankPreset(), { origin: "import", mine: false, builtin: false })).toBe(false);
    expect(withoutCode(doc).scene.layers.map((l) => l.type)).toEqual(["gradient"]);
  });

  it("indents and outdents lines with Tab and finds lines", () => {
    const text = "a\nb\nc";
    expect(indent(text, 0, 0, false)).toEqual({ text: "  a\nb\nc", start: 2, end: 2 });
    expect(indent(text, 0, 3, false).text).toBe("  a\n  b\nc");
    expect(indent("  a\n  b", 0, 7, true).text).toBe("a\nb");
    expect(lineAt(text, 0)).toBe(1);
    expect(lineAt(text, 4)).toBe(3);
    expect(offsetOfLine(text, 3)).toBe(4);
    expect(offsetOfLine(text, 9)).toBe(text.length);
  });
});

describe("drafts in this browser", () => {
  afterEach(() => localStorage.clear());

  it("are kept per person and preset, and checked when read", () => {
    const doc = blankPreset();
    expect(writeDraft("u1", "builtin:aurora", { version: 3, at: 1, doc })).toBe(true);
    expect(readDraft("u1", "builtin:aurora")?.version).toBe(3);
    expect(readDraft("u2", "builtin:aurora")).toBeNull();
    localStorage.setItem("sonara.visualizer.draft.u1.broken", "{not json");
    expect(readDraft("u1", "broken")).toBeNull();
    localStorage.setItem("sonara.visualizer.draft.u1.odd", JSON.stringify({ version: "3", at: 1, doc }));
    expect(readDraft("u1", "odd")).toBeNull();
    dropDraft("u1", "builtin:aurora");
    expect(readDraft("u1", "builtin:aurora")).toBeNull();
  });
});

describe("saving", () => {
  it("gives a copy its own pictures", () => {
    const added = addLayer(blankPreset(), "image")!;
    const withPicture = (ref: string): PresetDocument => ({
      ...added.doc,
      scene: { ...added.doc.scene, layers: added.doc.scene.layers.map((l) => (l.id === added.id ? { ...l, params: { ...l.params, image: ref } } : l)) },
    });
    const original = withPicture("asset:a1");
    const copy = withPicture("asset:b7");
    const edited = { ...original, meta: { ...original.meta, name: "Changed" } };
    const out = withCopiedAssets(edited, original, copy);
    expect(JSON.stringify(out)).toContain("asset:b7");
    expect(JSON.stringify(out)).not.toContain("asset:a1");
    expect(out.meta.name).toBe("Changed");
    expect(withCopiedAssets(edited, original, original)).toBe(edited);
  });

  it("says why it didn't work, next to the field when the server names one", () => {
    const doc = blankPreset();
    const conflict = new ApiError({ status: 409, code: "conflict", message: "Changed", details: { reason: "version", current_version: 4 } });
    expect(saveProblem(conflict, doc)).toEqual({ kind: "conflict", current: 4 });
    const refused = new ApiError({ status: 422, code: "invalid", message: "Invalid", details: { fields: { "document.meta.name": ["is too long"] } } });
    const problem = saveProblem(refused, doc);
    expect(problem.kind).toBe("refused");
    expect(problem.kind === "refused" && problem.placed[0]).toMatchObject({ at: "meta.name", tab: "details" });
    expect(saveProblem(new ApiError({ status: 413, code: "too_large", message: "Too large" }), doc).kind).toBe("message");
  });
});

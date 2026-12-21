/** ISF files (`.fs` with a JSON comment in front). The text stays in the preset as it is; `exportIsf` gives it back. */
import { dialectOf, planShader } from "../layers/shader/plan";
import { readIsfHeader } from "../layers/shader/isf";
import { cleanText } from "../scene/schema";
import type { PresetDocument } from "../scene/types";
import { codeOf, creditsOf, presetOf, UNSEEN, type ShaderCredits, type ShaderImport } from "./shader";

const words = (value: unknown, max: number) => (typeof value === "string" ? cleanText(value, max).trim() : "");

export function importIsf(text: string, options: ShaderCredits = {}): ShaderImport {
  const code = text.replace(/\r\n?/g, "\n").replace(/^\ufeff/, "");
  const header = readIsfHeader(code);
  if (!header) return { preset: null, problems: [{ line: 1, message: "This isn’t an ISF shader: it has to begin with a comment that holds a description as JSON." }], notes: [], compatibility: "none", changes: [] };
  const plan = planShader(code);
  const found = creditsOf(code.slice(code.indexOf("*/") + 2));
  const credit = words(header.CREDIT, 100).replace(/^by\s+/i, "");
  const credits = { name: options.name?.trim() || "ISF shader", author: options.author?.trim() || credit || found.author, license: options.license?.trim() || found.license, homepage: options.homepage?.trim() ?? "" };
  const categories = Array.isArray(header.CATEGORIES) ? header.CATEGORIES.map((c) => words(c, 40).toLowerCase()).filter(Boolean) : [];
  const { doc, notes: changes } = presetOf(code, plan, credits, words(header.DESCRIPTION, 1000), ["isf", "imported", ...categories].slice(0, 8));
  const kept = doc?.scene.layers[0]?.params.code === code;
  const problems = plan.issues.map(({ line, message }) => ({ line, message }));
  if (doc && !kept) problems.push({ line: 1, message: "The text is too long for a preset." });
  const names = plan.params.map((p) => p.name);
  const notes = [...plan.notes];
  if (names.includes("startImage") && names.includes("endImage")) notes.push("It’s made as a transition between two pictures; here it shows the cover.");
  else if (names.includes("inputImage")) notes.push("It’s made as an effect on a picture; here it works on the cover.");
  return {
    preset: kept ? doc : null,
    problems,
    notes: [...notes, ...(credits.license ? [] : ["The file names no license. Ask the author before you share the preset."]), UNSEEN],
    compatibility: problems.length ? "none" : notes.length ? "partly" : "full",
    changes,
  };
}

export function exportIsf(preset: PresetDocument): string | null {
  return codeOf(preset, (text) => dialectOf(text) === "isf");
}

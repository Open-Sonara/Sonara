/**
 * Shadertoy shaders, from pasted text: nothing is loaded from the site. The text stays in the preset as it is, so
 * `exportShadertoy` gives back what came in.
 */
import type { Channel } from "../layers/shader/plan";
import { dialectOf, planShader } from "../layers/shader/plan";
import { CHANNEL_LINE, setChannel } from "../layers/shader/shadertoy";
import type { PresetDocument } from "../scene/types";
import { codeOf, creditsOf, presetOf, UNSEEN, type ShaderCredits, type ShaderImport } from "./shader";

export interface ShadertoyOptions extends ShaderCredits {
  /** Other tabs of the shader: "common" goes to all, the others are passes ("BufferA" …) that channels can show. */
  tabs?: { name: string; code: string }[];
  channels?: Partial<Record<0 | 1 | 2 | 3, Channel>>;
}

export interface ShadertoyImport extends ShaderImport {
  /** What iChannel0 … 3 show; "none" for the ones it doesn't read. */
  channels: Channel[];
}

const NO_LICENSE = "The text names no license. Shadertoy counts such shaders as CC BY-NC-SA 3.0: for yourself it’s fine, but you may not share or publish the preset as your own or for money. Ask the author, or add the license they gave.";

/** Puts the tabs of a shader into one text. */
function joined(text: string, tabs: ShadertoyOptions["tabs"] = []): string {
  if (!tabs.length) return text;
  const common = tabs.filter((t) => /^common$/i.test(t.name)).map((t) => t.code);
  const passes = tabs.filter((t) => !/^common$/i.test(t.name)).map((t) => `#pragma pass ${t.name.replace(/\W/g, "")}\n${t.code}`);
  return [...common, ...passes, `#pragma pass main\n${text}`].join("\n");
}

export function importShadertoy(text: string, options: ShadertoyOptions = {}): ShadertoyImport {
  let code = joined(text.replace(/\r\n?/g, "\n"), options.tabs);
  for (const [n, what] of Object.entries(options.channels ?? {})) code = setChannel(code, Number(n) as 0 | 1 | 2 | 3, what);
  if (dialectOf(code) !== "shadertoy") return { preset: null, problems: [{ line: 1, message: "This isn’t a Shadertoy shader: the function “void mainImage(out vec4 fragColor, in vec2 fragCoord)” is missing." }], notes: [], compatibility: "none", changes: [], channels: [] };
  const plan = planShader(code);
  const found = creditsOf(code);
  const credits = { name: options.name?.trim() || "Shadertoy shader", author: options.author?.trim() || found.author, license: options.license?.trim() || found.license, homepage: options.homepage?.trim() ?? "" };
  const { doc, notes: changes } = presetOf(code, plan, credits, "Imported from Shadertoy.", ["shadertoy", "imported"]);
  const kept = doc?.scene.layers[0]?.params.code === code;
  const problems = plan.issues.map(({ line, message }) => ({ line, message }));
  if (doc && !kept) problems.push({ line: 1, message: "The text is too long for a preset." });
  return {
    preset: kept ? doc : null,
    problems,
    notes: [...plan.notes, ...(credits.license ? [] : [NO_LICENSE]), UNSEEN],
    compatibility: problems.length ? "none" : plan.notes.length ? "partly" : "full",
    changes,
    channels: plan.channels,
  };
}

/** The shader as it came in (without the lines that say what channels show), or null when there is none. */
export function exportShadertoy(preset: PresetDocument): string | null {
  const code = codeOf(preset, (text) => dialectOf(text) === "shadertoy");
  return code === null ? null : code.replace(new RegExp(`${CHANNEL_LINE.source}\\n?`, "gm"), "");
}

/**
 * Reads the code of a shader layer and says what to run: which kind of code it is (Sonara's own, a Shadertoy shader, an
 * ISF shader), its passes, the values it asks for, what can't work and what works differently. Only text in, only data
 * out: the graphics card isn't asked here.
 *
 * Sections begin with a line `#pragma pass <name> <size>` or `#pragma vertex <columns> <rows>`; what stands before the
 * first one belongs to all. Lines keep their numbers in every piece, so a compiler's message fits the person's text.
 */
import { checkShader, SHADER_LIMITS, type Range, type ShaderCost } from "../../scene/shader-check";
import { addCost, addIssues, emptyPlan, issue, MOST_PASSES, rangesOf, SAFE, sectionsOf, type Dialect, type ShaderPlan } from "./common";
import { readDeclared, Slots } from "./declare";
import { ISF_START, planIsf } from "./isf";
import { planShadertoy } from "./shadertoy";

export type { Channel, Dialect, PlanPass, ShaderPlan } from "./common";

export function dialectOf(code: string): Dialect {
  if (ISF_START.test(code)) return "isf";
  return /\bvoid\s+mainImage\s*\(/.test(code) && !/\bvec4\s+draw\s*\(\s*vec2/.test(code) ? "shadertoy" : "sonara";
}

// Sonara's own --------------------------------------------------------------------------------------------------------

/** What the helpers of glsl.ts and the ones below cost. */
const HELPERS: Record<string, Partial<ShaderCost>> = {
  centered: { work: 4 },
  turned: { work: 14 },
  hash1: { work: 8 },
  hash: { work: 12 },
  hash2: { work: 14 },
  noise: { work: 80 },
  fbm: { rounds: 4, work: 360 },
  spectrum: { reads: 1, work: 10 },
  spectrumLR: { reads: 1, work: 10 },
  spectrumPeak: { reads: 1, work: 10 },
  wave: { reads: 1, work: 10 },
  waveLR: { reads: 1, work: 10 },
  palette: { reads: 1, work: 10 },
  ramp: { reads: 1, work: 14 },
  artwork: { reads: 1, work: 14 },
  premul: { work: 1 },
  over: { work: 3 },
  luma: { work: 3 },
  edge: { work: 4 },
  pick: { reads: 1, work: 12 },
  picture: { reads: 1, work: 9 },
  grain: { reads: 1, work: 9 },
  jitter: { reads: 1, work: 11 },
  band: { work: 3 },
  decay: { work: 8 },
  previous: { reads: 1, work: 8 },
};
/** Names the header takes; a pass can't have one of them. */
const TAKEN = new Set([...Object.keys(HELPERS), "draw", "place", "vData", "vUv", "uPrevious", "uBands"]);

const OWN_HELPERS = `uniform float uBands[32];
/** One of 32 bands from low (0) to high (31), 0–1. */
float band(int i) { return uBands[clamp(i, 0, 31)]; }
/** What is left of something after this frame when it takes so many seconds to fade: the same at any frame rate. */
float decay(float seconds) { return exp(-uDelta / max(seconds, 1e-3)); }
`;
const PREVIOUS = `uniform sampler2D uPrevious;
/** This picture one frame ago; transparent in the first. */
vec4 previous(vec2 uv) { return texture(uPrevious, uv); }
`;

const ownMain = (last: boolean) => `${SAFE}void main() { fragColor = sonaraSafe(draw(vUv), ${last ? "0.0, 16.0" : "-4096.0, 4096.0"}); }\n`;

const PLACE_MAIN = `
void main() {
  ivec2 corner = ivec2[6](ivec2(0, 0), ivec2(1, 0), ivec2(0, 1), ivec2(0, 1), ivec2(1, 0), ivec2(1, 1))[gl_VertexID % 6];
  int cell = gl_VertexID / 6;
  vUv = vec2(ivec2(cell % uGrid.x, cell / uGrid.x) + corner) / vec2(uGrid);
  vData = vec4(0.0);
  gl_Position = place(vUv);
}
`;
export const PLACE_BEFORE = "uniform ivec2 uGrid;\nout vec2 vUv;\nout vec4 vData;\n";

function planOwn(code: string, uniforms: string): ShaderPlan {
  const plan = emptyPlan("sonara");
  const sections = sectionsOf(code, plan.issues);
  const slots = new Slots();
  readDeclared(code, slots);
  for (const p of slots.problems) plan.issues.push(issue(p.line, p.message));
  plan.params = slots.params;
  const ranges: Record<string, Range> = { uDetail: [0.25, 2], uMotion: [0, 1], uIntensity: [0, 1], uSeed: [0, 1], uPaletteCount: [2, 6], ...rangesOf(plan.params) };
  const passes = sections.filter((s) => s.kind === "pass").slice(0, MOST_PASSES);
  const vertex = sections.find((s) => s.kind === "vertex");
  const samplers = passes.filter((s) => s.name !== "main").map((s) => s.name);
  const head = `${uniforms}${OWN_HELPERS}${samplers.length ? `uniform sampler2D ${samplers.join(", ")};\n` : ""}`;

  for (const section of passes) {
    const { name, line, more, text } = section;
    if (TAKEN.has(name) || plan.params.some((p) => p.name === name)) plan.issues.push(issue(line, `“${name}” is the name of something else; call the pass something different.`));
    const last = name === "main";
    const report = checkShader(text, { entry: ["draw"], known: HELPERS, ranges });
    addIssues(plan, report.issues);
    if (!report.functions.has("draw") && !report.issues.length) plan.issues.push(issue(line, `${last ? "The code" : `The pass “${name}”`} needs a function “vec4 draw(vec2 uv)”.`));
    const scale = last ? 1 : Number(more[0] ?? 1);
    if (!(scale >= 0.02 && scale <= 1)) plan.issues.push(issue(line, "The size of a pass goes from 0.02 to 1."));
    const again = report.names.has("previous") || report.names.has("uPrevious");
    if (last && again && vertex) plan.issues.push(issue(line, "“previous” can’t be used together with #pragma vertex; keep the picture in a pass of its own."));
    const feedback = again || (!last && report.names.has(name));
    plan.passes.push({ name, body: text, before: `${head}${last && vertex ? "in vec4 vData;\n" : ""}${again ? PREVIOUS : ""}`, main: ownMain(last), raw: false, scale: Math.max(0.02, Math.min(1, scale || 1)), feedback, cost: report.cost });
    addCost(plan, report.cost, scale || 1);
  }
  if (vertex) {
    const [columns = 64, rows = 64] = vertex.more.map(Number);
    const most = SHADER_LIMITS.grid;
    if (!(Number.isInteger(columns) && Number.isInteger(rows) && columns >= 1 && rows >= 1 && columns <= most && rows <= most)) plan.issues.push(issue(vertex.line, `The grid needs two whole numbers up to ${most}: #pragma vertex 96 64`));
    const report = checkShader(vertex.text, { entry: ["place"], known: HELPERS, ranges });
    addIssues(plan, report.issues);
    if (!report.functions.has("place") && !report.issues.length) plan.issues.push(issue(vertex.line, "The vertex part needs a function “vec4 place(vec2 uv)”."));
    plan.grid = { columns, rows, body: `${vertex.text}${PLACE_MAIN}`, before: `${head}${PLACE_BEFORE}` };
  }
  return plan;
}

/** `uniforms`: lines for the layer's own parameters (u_p1 …), for code in Sonara's dialect. */
export function planShader(code: string, uniforms = ""): ShaderPlan {
  const dialect = dialectOf(code);
  const plan = dialect === "isf" ? planIsf(code) : dialect === "shadertoy" ? planShadertoy(code) : planOwn(code, uniforms);
  plan.issues.sort((a, b) => a.line - b.line);
  return plan;
}

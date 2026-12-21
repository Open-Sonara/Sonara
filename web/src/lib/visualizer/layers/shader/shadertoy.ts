/**
 * Shaders written for Shadertoy: `void mainImage(out vec4 fragColor, in vec2 fragCoord)`. The text stays as it is; the
 * uniforms it expects are put before it. More than one tab goes into one text with `#pragma pass` and `#pragma common`,
 * and a line `#pragma iChannel1 noise` says what a channel shows, where the usual guess is wrong.
 */
import { checkShader } from "../../scene/shader-check";
import { addCost, addIssues, checkForeign, emptyPlan, guardedNote, issue, liftGlobals, MOST_PASSES, rangesOf, SAFE, sectionsOf, type Channel, type ShaderPlan } from "./common";
import { readDeclared, Slots } from "./declare";

const UNIFORMS = `uniform vec3 iResolution;
uniform float iTime, iTimeDelta, iFrameRate, iSampleRate;
uniform int iFrame;
uniform vec4 iMouse, iDate;
uniform float iChannelTime[4];
uniform vec3 iChannelResolution[4];
uniform sampler2D iChannel0, iChannel1, iChannel2, iChannel3;
out vec4 sonaraColor;
`;
/** Names of the first Shadertoy years, only where a shader still uses them. */
const OLD: Record<string, string> = { iGlobalTime: "iTime", texture2D: "texture", texture2DLodEXT: "textureLod", texture2DLod: "textureLod", texture2DGradEXT: "textureGrad", texture2DProj: "textureProj" };
const GIVEN = new Set(["iResolution", "iTime", "iTimeDelta", "iFrameRate", "iSampleRate", "iFrame", "iMouse", "iDate", "iChannelTime", "iChannelResolution", "iChannel0", "iChannel1", "iChannel2", "iChannel3"]);

const main = (last: boolean, first: string) => `
${SAFE}void main() {
  vec4 color = vec4(0.0, 0.0, 0.0, 1.0);
  ${first}
  mainImage(color, gl_FragCoord.xy);
  sonaraColor = ${last ? "vec4(sonaraSafe(color, 0.0, 1.0).rgb, 1.0)" : "sonaraSafe(color, -4096.0, 4096.0)"};
}
`;

export const CHANNEL_LINE = /^[ \t]*#[ \t]*pragma[ \t]+iChannel([0-3])[ \t]+([A-Za-z]\w*)[^\n]*$/gm;
const CHOICES = new Set(["audio", "cover", "noise", "image", "last", "none"]);
/** What the music page usually has: the sound first. The cover comes second, as no other picture is at hand. */
const USUAL: readonly Channel[] = ["audio", "cover", "noise", "noise"];

export function planShadertoy(code: string): ShaderPlan {
  const plan = emptyPlan("shadertoy");
  const sections = sectionsOf(code, plan.issues).filter((s) => {
    if (s.kind === "vertex") plan.issues.push(issue(s.line, "A Shadertoy shader has no vertex part."));
    return s.kind === "pass";
  });
  const passes = sections.slice(0, MOST_PASSES);
  const others = passes.filter((s) => s.name !== "main").map((s) => s.name);
  const slots = new Slots();
  readDeclared(code, slots, GIVEN);
  for (const p of slots.problems) plan.issues.push(issue(p.line, p.message));
  plan.params = slots.params;

  const set = new Map<number, Channel>();
  for (const [whole, channel, what] of code.matchAll(CHANNEL_LINE)) {
    const line = () => code.slice(0, code.indexOf(whole)).split("\n").length;
    if (CHOICES.has(what)) set.set(Number(channel), what as Channel);
    else if (others.includes(what)) set.set(Number(channel), `pass:${what}`);
    else plan.issues.push(issue(line(), `iChannel${channel} can show ${[...CHOICES, ...others].join(", ")}; “${what}” isn’t one of them.`));
  }
  plan.channels = USUAL.map((usual, i) => set.get(i) ?? usual);

  // 0 at the start and never less: "ZERO" in many shaders is min(iFrame, 0), which keeps compilers from unrolling loops.
  const ranges = { iFrame: [0, 1e9] as const, iTime: [0, 1e9] as const, ...rangesOf(plan.params) };
  const names = new Set<string>();
  for (const { name, text, line } of passes) {
    const last = name === "main";
    const lifted = liftGlobals(text);
    const report = checkForeign(lifted.text, { entry: ["mainImage"], ranges });
    for (const n of report.names) names.add(n);
    addIssues(plan, report.issues);
    if (!report.functions.has("mainImage") && !report.issues.length) plan.issues.push(issue(line, "This part needs a function “void mainImage(out vec4 fragColor, in vec2 fragCoord)”."));
    if (report.guarded.length) plan.notes.push(guardedNote(report.guarded));
    const macros = Object.entries(OLD).filter(([old]) => report.names.has(old));
    const own = plan.channels.findIndex((c, i) => (c === `pass:${name}` || (last && c === "last")) && report.names.has(`iChannel${i}`)) >= 0;
    plan.passes.push({
      name,
      body: report.text,
      before: `${UNIFORMS}${macros.map(([old, now]) => `#define ${old} ${now}\n`).join("")}${report.counters ? `${report.counters}\n` : ""}`,
      main: main(last, lifted.first),
      raw: true,
      scale: 1,
      feedback: own,
      cost: report.cost,
    });
    addCost(plan, report.cost, 1);
  }
  plan.channels = plan.channels.map((c, i) => (names.has(`iChannel${i}`) ? c : "none"));
  plan.channels.forEach((c, i) => {
    if (c === "noise" && !set.has(i)) plan.notes.push(`iChannel${i} shows noise. The picture, video or keyboard the author may have used isn’t part of the code.`);
  });
  if (names.has("iMouse")) plan.notes.push("The mouse only does something while the visualizer reacts to the pointer.");
  return plan;
}

/** `#pragma iChannel1 cover` in the text: replaced where there is one, else put in front (line numbers move by one). */
export function setChannel(code: string, channel: 0 | 1 | 2 | 3, what: Channel): string {
  const line = `#pragma iChannel${channel} ${what.replace(/^pass:/, "")}`;
  let found = false;
  const changed = code.replace(CHANNEL_LINE, (whole, n: string) => {
    if (Number(n) !== channel) return whole;
    found = true;
    return line;
  });
  return found ? changed : `${line}\n${code}`;
}

/** Whether a text is worth trying as a Shadertoy shader: what it says about itself isn't asked. */
export const isShadertoy = (code: string): boolean => checkShader(code, { guard: 8 }).functions.has("mainImage");

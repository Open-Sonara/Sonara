/** Compiles programs without blocking, and shares equal ones: a preset shown again starts at once. */
import type { GlContext } from "./context";
import { fragmentSource, parseErrors, VERTEX } from "./glsl";
import { Program, ShaderError } from "./program";
import type { ProgramOptions } from "./scope";

interface Entry {
  key: string;
  ready: Promise<Program>;
  program: Program | null;
  users: number;
  freed: number;
}

/** Programs nobody uses right now, kept for the next time. */
const SPARE = 24;
const COMPLETION_STATUS_KHR = 0x91b1;
const LONGEST_WAIT_MS = 20_000;
const pause = (ms: number) => new Promise<void>((done) => setTimeout(done, ms));

/** The context went away. Whoever sees this waits for the stage to start again. */
export class ContextLost extends Error {
  constructor() {
    super("The graphics context was lost.");
    this.name = "ContextLost";
  }
}

export class ProgramCache {
  private readonly entries = new Map<string, Entry>();
  private clock = 0;

  constructor(private readonly context: GlContext) {}

  async get(body: string, options: ProgramOptions): Promise<Program> {
    const key = JSON.stringify([body, options.before, options.defines, options.raw, options.main, options.vertex, options.varyings]);
    let entry = this.entries.get(key);
    if (!entry) {
      entry = { key, ready: this.build(body, options), program: null, users: 0, freed: 0 };
      this.entries.set(key, entry);
    }
    entry.users += 1;
    try {
      entry.program = await entry.ready;
      return entry.program;
    } catch (error) {
      this.entries.delete(key);
      throw error;
    }
  }

  release(program: Program): void {
    const all = [...this.entries.values()];
    const entry = all.find((e) => e.program === program);
    if (entry) {
      entry.users -= 1;
      entry.freed = this.clock += 1;
    }
    const spare = all.filter((e) => e.users <= 0 && e.program).sort((a, b) => a.freed - b.freed);
    if (spare.length > SPARE) this.drop(spare[0]);
  }

  private drop(entry: Entry): void {
    this.entries.delete(entry.key);
    if (!entry.program) return;
    this.context.live -= 1;
    if (!this.context.lost) this.context.gl.deleteProgram(entry.program.handle);
  }

  dispose(): void {
    for (const entry of [...this.entries.values()]) this.drop(entry);
  }

  private async build(body: string, options: ProgramOptions): Promise<Program> {
    const { context } = this;
    const { gl, caps } = context;
    const { source, headerLines } = fragmentSource(body, options);
    const vertex = gl.createShader(gl.VERTEX_SHADER);
    const fragment = gl.createShader(gl.FRAGMENT_SHADER);
    const handle = gl.createProgram();
    if (!vertex || !fragment) throw new ContextLost();
    context.live += 1;
    const forget = () => {
      gl.deleteShader(vertex);
      gl.deleteShader(fragment);
    };
    gl.shaderSource(vertex, options.vertex ?? VERTEX);
    gl.shaderSource(fragment, source);
    for (const shader of [vertex, fragment]) {
      gl.compileShader(shader);
      gl.attachShader(handle, shader);
    }
    if (options.varyings) gl.transformFeedbackVaryings(handle, options.varyings, gl.INTERLEAVED_ATTRIBS);
    gl.linkProgram(handle);

    if (caps.parallelCompile) {
      for (let waited = 0; waited < LONGEST_WAIT_MS && !context.lost && !gl.getProgramParameter(handle, COMPLETION_STATUS_KHR); waited += 8) await pause(8);
    }
    if (!context.lost && gl.getProgramParameter(handle, gl.LINK_STATUS)) {
      forget();
      return new Program(gl, handle);
    }
    context.live -= 1;
    if (context.lost || gl.isContextLost()) throw new ContextLost();
    const logOf = (shader: WebGLShader) => (gl.getShaderParameter(shader, gl.COMPILE_STATUS) ? "" : gl.getShaderInfoLog(shader) || "The shader couldn’t be compiled.");
    const said = logOf(fragment);
    const log = said || logOf(vertex) || gl.getProgramInfoLog(handle) || "The shader couldn’t be linked.";
    forget();
    gl.deleteProgram(handle);
    throw new ShaderError(parseErrors(log, said ? headerLines : (options.vertexLines ?? 0), body.split("\n").length), options.label ?? "");
  }
}

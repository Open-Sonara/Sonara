/** How long the graphics card works on a frame, where the browser lets us ask (`EXT_disjoint_timer_query_webgl2`). */
interface DisjointTimer {
  TIME_ELAPSED_EXT: number;
  GPU_DISJOINT_EXT: number;
}

export class GpuTimer {
  /** Milliseconds, smoothed; null = unknown. */
  ms: number | null = null;
  private readonly ext: DisjointTimer | null;
  private readonly waiting: WebGLQuery[] = [];
  private readonly spare: WebGLQuery[] = [];
  private active: WebGLQuery | null = null;

  constructor(private readonly gl: WebGL2RenderingContext) {
    this.ext = gl.getExtension("EXT_disjoint_timer_query_webgl2") as DisjointTimer | null;
  }

  begin(): void {
    if (!this.ext || this.active || this.waiting.length > 4) return;
    this.active = this.spare.pop() ?? this.gl.createQuery();
    if (this.active) this.gl.beginQuery(this.ext.TIME_ELAPSED_EXT, this.active);
  }

  end(): void {
    const { gl, ext } = this;
    if (!ext) return;
    if (this.active) {
      gl.endQuery(ext.TIME_ELAPSED_EXT);
      this.waiting.push(this.active);
      this.active = null;
    }
    const first = this.waiting[0];
    if (!first || !gl.getQueryParameter(first, gl.QUERY_RESULT_AVAILABLE)) return;
    this.waiting.shift();
    this.spare.push(first);
    if (gl.getParameter(ext.GPU_DISJOINT_EXT)) return;
    const ms = (gl.getQueryParameter(first, gl.QUERY_RESULT) as number) / 1e6;
    this.ms = this.ms === null ? ms : this.ms + (ms - this.ms) * 0.1;
  }

  dispose(lost: boolean): void {
    if (!lost) for (const query of [this.active, ...this.waiting, ...this.spare]) this.gl.deleteQuery(query);
    this.waiting.length = this.spare.length = 0;
    this.active = null;
  }
}

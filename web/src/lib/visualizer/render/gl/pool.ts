/** Render targets that are only needed during a frame: taken, given back, reused, and freed when nobody wants the size any more. */
import type { GlContext } from "./context";
import { GlScope } from "./scope";
import type { RenderTarget, TextureFormat } from "./targets";

interface Entry {
  target: RenderTarget;
  /** What was asked for: the target's own format may be a replacement. */
  format: TextureFormat;
  samples: number;
  busy: boolean;
  idle: number;
}

const FORGET_AFTER_FRAMES = 90;

export class TargetPool {
  private readonly scope: GlScope;
  private readonly entries: Entry[] = [];

  constructor(context: GlContext) {
    this.scope = new GlScope(context, "pool");
  }

  take(width: number, height: number, format: TextureFormat = "rgba16f", depth = false, samples = 0): RenderTarget {
    for (let i = 0; i < this.entries.length; i += 1) {
      const e = this.entries[i];
      if (e.busy || e.format !== format || e.samples !== samples || e.target.width !== width || e.target.height !== height || e.target.depth !== depth) continue;
      e.busy = true;
      e.idle = 0;
      return e.target;
    }
    const target = this.scope.target({ width, height, format, depth, samples });
    this.entries.push({ target, format, samples, busy: true, idle: 0 });
    return target;
  }

  give(target: RenderTarget | null): void {
    for (let i = 0; i < this.entries.length; i += 1) if (this.entries[i].target === target) this.entries[i].busy = false;
  }

  /** Once per frame, after everything was given back. */
  sweep(): void {
    for (let i = this.entries.length - 1; i >= 0; i -= 1) {
      const e = this.entries[i];
      if (e.busy) continue;
      e.idle += 1;
      if (e.idle <= FORGET_AFTER_FRAMES) continue;
      this.scope.free(e.target);
      this.entries.splice(i, 1);
    }
  }

  dispose(): void {
    this.entries.length = 0;
    this.scope.dispose();
  }
}

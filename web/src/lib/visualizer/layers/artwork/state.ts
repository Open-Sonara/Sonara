/** Everything about the cover that moves, worked out once per frame; gl.ts and flat.ts only draw it. */
import { applyBandMap, createBandMap, glide, type BandMap } from "../../analysis/features";
import type { AnalysisFrame } from "../../analysis/frame";
import type { LayerEnv, Space, UpdateContext } from "../../render/types";
import { CoverTurn } from "../shared/cover";
import { NEAR_SHIFT, Viewpoint } from "../shared/parallax";
import { newRegion, regionOf, unitOf } from "../shared/place";
import type { PlaneAt } from "../shared/plane";
import { armAngle, Drops, layoutOf, sleeveWay, type Layout, type Style } from "./shape";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** Levels from the bottom of the ring to its top, on each side. */
export const RING = 64;
/** Each value becomes a little like its neighbors: a line instead of a comb. */
function soften(values: Float32Array): void {
  let before = values[0];
  for (let i = 0; i < values.length; i += 1) {
    const own = values[i];
    values[i] = (before + 2 * own + values[Math.min(values.length - 1, i + 1)]) / 4;
    before = own;
  }
}

const SECONDS: Record<string, number> = { fade: 0.9, flip: 1, slide: 0.9, pieces: 1.5 };

export class ArtworkState {
  readonly cover = new CoverTurn();
  readonly layout: Layout = { x: 0, y: 0, half: 1 };
  readonly ring = new Drops(RING, 0.7);
  /** For the pieces: the 32 bands. */
  readonly bands = new Drops(32, 0.9);
  readonly at: PlaneAt = { x: 0, y: 0, z: 0, yaw: 0, pitch: 0, roll: 0, scale: 1 };
  /** The camera of a scene with 3D layers, so the cover stands in that space. */
  space: Space | undefined;
  style: Style = "square";
  change = "fade";
  /** Radians. */
  angle = 0;
  arm = 0;
  pulse = 0;
  shown = true;
  /** 0 = the record is in its sleeve. */
  peek = 1;
  sleeve = 1;
  dirty = true;
  private map: BandMap | null = null;
  private readonly goal = new Float32Array(RING);
  private readonly region = newRegion();
  private readonly way = { out: 1, change: 1 };
  private readonly view = new Viewpoint();
  private pointerX = 0;
  private pointerY = 0;
  private armStarted = false;

  constructor(readonly env: LayerEnv<P>) {}

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    const { frame, dt, size, motion } = ctx;
    this.space = ctx.space;
    this.style = params.str("style") as Style;
    this.change = params.str("change");
    this.shown = params.str("when") === "always" || ctx.media.video === null;
    const seconds = this.style === "record" ? 2 : SECONDS[this.change];
    const turned = this.cover.update(ctx, seconds, true);
    const { way } = this.cover;
    sleeveWay(this.style === "record" && !this.cover.gentle ? way : 1, this.way);
    this.peek = this.way.out;
    this.sleeve = this.style === "record" && !this.cover.gentle ? this.way.change : way;

    const unit = unitOf(size);
    regionOf(params.str("place"), size, ctx.media.insets, unit * 0.055, this.region);
    const arm = params.bool("arm");
    layoutOf(this.style, arm, params.num("size"), this.region, this.layout);

    const still = params.bool("still");
    if (!still) this.angle = (this.angle + (params.num("turn") * dt * Math.PI) / 30) % (Math.PI * 2);
    const wantedArm = armAngle(frame.trackId === null || way < 0.6 ? -1 : frame.duration > 0 ? frame.position / frame.duration : 0);
    this.arm = this.armStarted ? this.arm + (wantedArm - this.arm) * glide(ctx.wall, 0.35) : wantedArm;
    this.armStarted = true;

    this.pulse = Math.max(this.pulse * Math.exp(-dt / 0.2), frame.bass * frame.bass);
    this.sway(ctx, still ? 0 : params.num("tilt") * motion);
    this.at.scale = (this.layout.half / size.height) * 2 * (1 + (still ? 0 : params.num("pulse") * 0.07 * motion * this.pulse));
    this.at.x = (this.layout.x * 2 - size.width) / size.height;
    this.at.y = 1 - (this.layout.y * 2) / size.height;
    // Near things move against the viewpoint more than far ones (the blurred cover's own parallax).
    const depth = still ? 0 : params.num("parallax");
    if (depth > 0) {
      this.view.update(ctx);
      this.at.x -= this.view.x * depth * NEAR_SHIFT;
      this.at.y -= this.view.y * depth * NEAR_SHIFT;
    }

    const ringed = params.str("ring") !== "none";
    const pieces = this.style === "square" && params.num("pieces") > 1;
    if (ringed) this.measure(frame, dt, ctx.time);
    if (pieces) this.bands.step(frame.bands, dt);
    this.dirty = this.shown && (turned || dt > 0 || ctx.palette.gliding || this.dirty);
  }

  private sway(ctx: UpdateContext, amount: number): void {
    const { pointer, time, wall } = ctx;
    const follow = glide(wall, 0.25);
    this.pointerX += ((pointer.active ? pointer.x : 0) - this.pointerX) * follow;
    this.pointerY += ((pointer.active ? pointer.y : 0) - this.pointerY) * follow;
    this.at.yaw = amount * (17 * Math.sin(time * 0.43 + 0.6) + 5 * Math.sin(time * 0.71) + 16 * this.pointerX);
    this.at.pitch = amount * (7 * Math.sin(time * 0.34 + 2.1) + 3 * Math.sin(time * 0.83) - 12 * this.pointerY);
    this.at.roll = amount * 1.6 * Math.sin(time * 0.29);
  }

  private measure(frame: AnalysisFrame, dt: number, time: number): void {
    const { goal } = this;
    if (frame.hasSpectrum) {
      if (!this.map || this.map.bins !== frame.bins || this.map.sampleRate !== frame.sampleRate) this.map = createBandMap(RING, frame.bins, frame.sampleRate, { from: 40, to: 14_000 });
      applyBandMap(this.map, frame.spectrum, goal, frame.lift);
    } else {
      const { bands } = frame;
      for (let i = 0; i < RING; i += 1) {
        const at = ((i + 0.5) / RING) * bands.length - 0.5;
        const j = Math.max(0, Math.floor(at));
        const value = bands[j] + (bands[Math.min(bands.length - 1, j + 1)] - bands[j]) * Math.max(0, at - j);
        goal[i] = value > 0 ? Math.min(1, Math.max(0, value + frame.lift)) : 0;
      }
    }
    // A slow swell, so that it doesn't look broken when there is nothing to measure.
    for (let i = 0; i < RING; i += 1) goal[i] = Math.max(goal[i] ** 2 * 1.1, 0.04 + 0.025 * Math.sin(time * 0.9 - i * 0.22));
    if (this.env.params.str("ring") === "line") for (let pass = 0; pass < 3; pass += 1) soften(goal);
    this.ring.step(goal, dt);
  }
}

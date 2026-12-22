/**
 * Parallax: when the viewpoint moves, what is near moves more than what is far. The viewpoint is the pointer while it rests
 * on the picture (and pointer reactions are allowed), otherwise a slow wander. Every layer that asks gets the same one for
 * the same moment, so a cover with depth and the blurred cover behind it move against each other. Reduced motion all but
 * stops it, as it does the camera.
 */
import { glide } from "../../analysis/features";
import type { UpdateContext } from "../../render/types";

/** How far the near layer (the cover) moves at depth 1, in halves of the picture's height. */
export const NEAR_SHIFT = 0.08;
/** How far the far layer (the blurred cover) moves at depth 1, in its own sampling units: about a fifth of the cover's way. */
export const FAR_SHIFT = 0.018;

export class Viewpoint {
  /** −1…1, y up. */
  x = 0;
  y = 0;

  update(ctx: Pick<UpdateContext, "pointer" | "time" | "wall" | "motion">): this {
    const { pointer, time, wall } = ctx;
    // Squared, as the camera's movement: with reduced motion (0.15) it all but stands.
    const calm = Math.min(1, ctx.motion) ** 2;
    const wantedX = (pointer.active ? pointer.x : 0.7 * Math.sin(time * 0.11 + 0.4)) * calm;
    const wantedY = (pointer.active ? pointer.y : 0.5 * Math.sin(time * 0.083 + 1.9)) * calm;
    const follow = glide(wall, 0.6);
    this.x += (wantedX - this.x) * follow;
    this.y += (wantedY - this.y) * follow;
    return this;
  }
}

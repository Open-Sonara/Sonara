import type { LayerEnv, LayerModule, Size, StageMedia, UpdateContext } from "../../render/types";
import { Seen } from "../shared/ink";
import { paintedLayer, Picture, type Painted, type Painter } from "../shared/painter";
import { lean, newRegion, regionOf, unitOf } from "../shared/place";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

class Image implements Painted {
  dirty = true;
  private ref = "";
  private picture: Picture | null = null;
  private arrived = false;
  private gone = false;
  private media: StageMedia;
  private readonly region = newRegion();
  private readonly seen = new Seen(6);

  constructor(private readonly env: LayerEnv<P>) {
    this.media = env.media;
  }

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    this.media = ctx.media;
    const ref = params.str("image");
    if (ref !== this.ref) {
      this.ref = ref;
      this.hold(null);
      if (ref.startsWith("asset:")) this.load(ref);
    }
    if (ref === "artwork" && ctx.media.artwork !== (this.picture?.source ?? null)) this.hold(ctx.media.artwork ? new Picture(ctx.media.artwork) : null);
    const { insets } = ctx.media;
    this.dirty =
      this.seen.see(params.num("size")).see(params.num("fill")).see(params.num("rounding")).see(params.revision).see(insets.left - insets.right).see(insets.top - insets.bottom).changed() || this.arrived;
    this.arrived = false;
  }

  private hold(picture: Picture | null): void {
    this.picture?.forget(this.env.gl);
    this.picture = picture;
    this.arrived = true;
  }

  private load(ref: string): void {
    void this.media.image(ref.slice(6)).then(
      (bitmap) => {
        if (this.gone || this.ref !== ref) return;
        if (bitmap) this.hold(new Picture(bitmap));
        else this.env.report("The image of this preset is missing.");
      },
      () => undefined,
    );
  }

  paint(painter: Painter, size: Size): void {
    const { picture, region } = this;
    if (!picture) return;
    const { params } = this.env;
    const fill = params.num("fill");
    regionOf(params.str("place"), size, this.media.insets, unitOf(size) * 0.05 * (1 - fill), region);
    const shape = picture.width / picture.height;
    // Inside a square of the wanted size, up to covering everything.
    const side = Math.min(size.width, size.height) * params.num("size");
    const room = Math.min(1, region.width / side, region.height / side);
    const w = (shape > 1 ? side : side * shape) * room;
    const h = (shape > 1 ? side / shape : side) * room;
    const width = w + (size.width - w) * fill;
    const height = h + (size.height - h) * fill;
    const x = lean(region.x, region.width, w, region.alignX) * (1 - fill);
    const y = lean(region.y, region.height, h, region.alignY) * (1 - fill);
    painter.picture(picture, x, y, width, height, (params.num("rounding") * Math.min(width, height)) / 2, 1);
  }

  dispose(): void {
    this.gone = true;
    this.picture = null;
  }
}

export const create: LayerModule["create"] = (env) => paintedLayer(env, new Image(env as unknown as LayerEnv<P>));

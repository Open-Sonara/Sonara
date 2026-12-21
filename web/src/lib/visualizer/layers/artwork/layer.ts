/** The song's cover: a card, a turning record or CD, with light and levels around it. */
import type { LayerEnv, LayerInstance, LayerModule } from "../../render/types";
import type { PARAMS } from "./spec";
import { ArtworkState } from "./state";

type P = typeof PARAMS;

export const create: LayerModule["create"] = async (anyEnv) => {
  const env = anyEnv as unknown as LayerEnv<P>;
  const state = new ArtworkState(env);
  const layer: LayerInstance = {
    dirty: true,
    target: { depth: false },
    update(ctx) {
      state.update(ctx);
      layer.dirty = state.dirty;
      layer.target!.depth = state.style === "square" && env.params.num("pieces") > 1;
    },
    dispose: () => undefined,
  };
  if (env.gl) {
    const { GlArtwork } = await import("./gl");
    const art = await GlArtwork.create(env.gl, env);
    layer.drawGl = (target) => art.draw(state, target);
    layer.dispose = () => art.dispose();
  } else {
    const { FlatArtwork } = await import("./flat");
    const art = new FlatArtwork(env);
    layer.draw2d = (ctx, size) => art.draw(ctx, state, size);
    layer.dispose = () => art.dispose();
  }
  return layer;
};

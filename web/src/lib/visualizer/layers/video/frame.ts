/** Where a moving picture stands. Pure. */
import { lean, type Region } from "../shared/place";

export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** All of it inside a region (`share` of the room), leaning where the region leans. */
export function wholeIn(region: Region, shape: number, share: number, out: Box): Box {
  const width = Math.min(region.width, region.height * shape) * share;
  const height = width / shape;
  out.width = width;
  out.height = height;
  out.x = lean(region.x, region.width, width, region.alignX);
  out.y = lean(region.y, region.height, height, region.alignY);
  return out;
}

/** The part of a picture (u, v, width, height; 0–1) that fills a box without being bent, enlarged by `zoom`. */
export function cropFor(shape: number, box: number, zoom: number, out: Box): Box {
  const wide = shape > box;
  out.width = (wide ? box / shape : 1) / zoom;
  out.height = (wide ? 1 : shape / box) / zoom;
  out.x = (1 - out.width) / 2;
  out.y = (1 - out.height) / 2;
  return out;
}

/** Squarified treemap (Bruls, Huizing and van Wijk): rectangles whose areas are the values, as square as possible. */

export interface TreemapRect {
  /** The value's place in the input. */
  index: number;
  x: number;
  y: number;
  w: number;
  h: number;
}

/** Lays out positive values in a `width` × `height` box, largest first. Zero, negative and unknown values get none. */
export function treemapLayout(values: readonly (number | null)[], width: number, height: number): TreemapRect[] {
  const items = values.map((value, index) => ({ value: value ?? 0, index })).filter((i) => i.value > 0 && Number.isFinite(i.value));
  items.sort((a, b) => b.value - a.value || a.index - b.index);
  const total = items.reduce((sum, i) => sum + i.value, 0);
  if (total <= 0 || width <= 0 || height <= 0) return [];
  const scale = (width * height) / total;
  const out: TreemapRect[] = [];
  let box = { x: 0, y: 0, w: width, h: height };
  let row: { area: number; index: number }[] = [];
  let rowArea = 0;

  const worst = (side: number, sum: number, areas: { area: number }[]) => {
    let w = 0;
    const thick = sum / side;
    for (const { area } of areas) {
      const long = area / thick;
      w = Math.max(w, long / thick, thick / long);
    }
    return w;
  };
  const place = () => {
    const along = box.w < box.h;
    const side = along ? box.w : box.h;
    const thick = rowArea / side;
    let at = 0;
    for (const { area, index } of row) {
      const long = area / thick;
      out.push(along ? { index, x: box.x + at, y: box.y, w: long, h: thick } : { index, x: box.x, y: box.y + at, w: thick, h: long });
      at += long;
    }
    box = along ? { x: box.x, y: box.y + thick, w: box.w, h: box.h - thick } : { x: box.x + thick, y: box.y, w: box.w - thick, h: box.h };
    row = [];
    rowArea = 0;
  };

  for (const item of items) {
    const next = { area: item.value * scale, index: item.index };
    const side = Math.min(box.w, box.h);
    if (row.length > 0 && worst(side, rowArea + next.area, [...row, next]) > worst(side, rowArea, row)) place();
    row.push(next);
    rowArea += next.area;
  }
  if (row.length) place();
  return out;
}

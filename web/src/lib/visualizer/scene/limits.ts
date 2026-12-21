/** What a preset may contain. The same numbers go to the server with the catalog. */
export const LIMITS = {
  layers: 16,
  effects: 8,
  layer_effects: 2,
  mappings: 64,
  nodes: 64,
  edges: 128,
  controls: 12,
  control_targets: 8,
  assets: 4,
  /** Images inside a file, together, decoded. */
  asset_bytes: 1_500_000,
  asset_pixels: 2048,
  /** The document as JSON, without images. */
  document_bytes: 262_144,
  /** Shader text per parameter and per preset. */
  code_bytes: 65_536,
  code_total_bytes: 131_072,
  name: 100,
  description: 1000,
  author: 100,
  license: 60,
  homepage: 300,
  note: 300,
  label: 60,
  tags: 10,
  tag: 40,
  /** A text parameter. */
  text: 200,
  gradient_stops: 8,
  /** Timelines. */
  timeline_tracks: 24,
  timeline_keys: 2000,
  markers: 200,
} as const;

/** Ids of layers, controls, nodes … : they appear in paths ("layers.bars.params.gap"). */
export const ID = /^[a-z][a-z0-9_-]{0,39}$/;

/** UTF-8 bytes of a text, without encoding it. */
export function byteLength(text: string): number {
  let bytes = 0;
  for (let i = 0; i < text.length; i += 1) {
    const c = text.charCodeAt(i);
    if (c < 0x80) bytes += 1;
    else if (c < 0x800) bytes += 2;
    else if (c >= 0xd800 && c < 0xdc00) {
      bytes += 4;
      i += 1;
    } else bytes += 3;
  }
  return bytes;
}

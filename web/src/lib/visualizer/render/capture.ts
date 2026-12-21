/** A picture of the stage as a PNG. The size is the caller's; what the graphics card can't do is made smaller. */
export const MAX_CAPTURE = 8192;

export interface CaptureOptions {
  width: number;
  height: number;
  /** Without the background color and background layers, for stickers and layouts. */
  transparent?: boolean;
  /** Leaves out layers of these groups ("artwork", "text", "video") or types ("lyrics"): what isn't the person's to share. */
  without?: readonly string[];
}

/** Keeps the shape, within what is possible. */
export function captureSize(options: CaptureOptions, maxTexture: number): { width: number; height: number } {
  const most = Math.min(MAX_CAPTURE, maxTexture || MAX_CAPTURE);
  const width = Math.max(1, Math.round(Number.isFinite(options.width) ? options.width : 1920));
  const height = Math.max(1, Math.round(Number.isFinite(options.height) ? options.height : 1080));
  const k = Math.min(1, most / Math.max(width, height));
  return { width: Math.max(1, Math.round(width * k)), height: Math.max(1, Math.round(height * k)) };
}

export async function toPng(pixels: Uint8ClampedArray<ArrayBuffer>, width: number, height: number): Promise<Blob> {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("This browser can’t make pictures of this size.");
  ctx.putImageData(new ImageData(pixels, width, height), 0, 0);
  const blob = await new Promise<Blob | null>((done) => canvas.toBlob(done, "image/png"));
  canvas.width = canvas.height = 0;
  if (!blob) throw new Error("This browser can’t make pictures of this size.");
  return blob;
}

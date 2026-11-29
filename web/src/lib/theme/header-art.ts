import type { CSSProperties } from "react";
import type { ThemeBackground } from "@/lib/api/types";
import { artworkUrl } from "@/lib/library/track-mapping";

/**
 * Props for a page header with artwork (album, artist, playlist): marks it for the theme's header style and gives
 * the "artwork_blur" style its image (`--header-art`, a small thumbnail: it's blurred anyway).
 */
export function headerArt(url: string | null | undefined): { "data-page-header": ""; "data-has-art"?: ""; style?: CSSProperties } {
  const thumb = artworkUrl(url, 256);
  if (!thumb) return { "data-page-header": "" };
  return { "data-page-header": "", "data-has-art": "", style: { ["--header-art" as string]: `url("${thumb.replace(/["\\\n]/g, "")}")` } as CSSProperties };
}

/** CSS for a background image: `top` is full width from the top, the others as their CSS names say. */
export function backgroundImageStyle(b: Pick<ThemeBackground, "url" | "opacity"> & { fit: ThemeBackground["fit"] | (string & {}) }): CSSProperties {
  const image = `url("${b.url.replace(/["\\\n]/g, "")}")`;
  const base: CSSProperties = { backgroundImage: image, opacity: b.opacity };
  switch (b.fit) {
    case "cover":
      return { ...base, backgroundSize: "cover", backgroundPosition: "center", backgroundRepeat: "no-repeat" };
    case "contain":
      return { ...base, backgroundSize: "contain", backgroundPosition: "center", backgroundRepeat: "no-repeat" };
    case "tile":
      return { ...base, backgroundRepeat: "repeat", backgroundSize: "auto" };
    default:
      return { ...base, backgroundSize: "100% auto", backgroundPosition: "top center", backgroundRepeat: "no-repeat" };
  }
}


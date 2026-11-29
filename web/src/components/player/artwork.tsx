import Image from "next/image";
import { Disc3 } from "lucide-react";
import { artworkUrl, type ArtworkSize } from "@/lib/library/track-mapping";
import { cn } from "@/lib/utils";

/** Artwork (requested at a thumbnail size), or a quiet placeholder tile when there is none. */
export function Artwork({
  src,
  size,
  className,
  sizes = "56px",
  rounded = "rounded-md",
  alt = "",
  priority = false,
  dataAttrs,
}: {
  src: string | null | undefined;
  /** Thumbnail size to request from the API (`?size=`). */
  size?: ArtworkSize;
  className?: string;
  sizes?: string;
  rounded?: string;
  alt?: string;
  priority?: boolean;
  /** Data attributes for theme components (`data-card-art`, `data-np-art`…); undefined values are left out. */
  dataAttrs?: Record<`data-${string}`, string | undefined>;
}) {
  const url = size ? artworkUrl(src, size) : (src ?? null);
  return (
    <div className={cn("relative shrink-0 overflow-hidden bg-muted", rounded, className)} {...dataAttrs}>
      {url ? (
        // Artwork is served by the API behind the session cookie, so it is not optimised by Next.
        <Image src={url} alt={alt} fill sizes={sizes} unoptimized className="object-cover" priority={priority} />
      ) : (
        <div
          aria-hidden
          className="grid size-full place-items-center bg-[radial-gradient(circle_at_30%_25%,color-mix(in_oklab,var(--brand)_22%,transparent),transparent_65%)] text-muted-foreground"
        >
          <Disc3 className="size-[42%]" strokeWidth={1.5} />
        </div>
      )}
    </div>
  );
}

/** 2×2 mosaic of album covers for playlists without their own artwork. */
export function Mosaic({ urls, className, rounded = "rounded-md", size = 256, dataAttrs }: { urls: string[]; className?: string; rounded?: string; size?: ArtworkSize; dataAttrs?: Record<`data-${string}`, string | undefined> }) {
  if (urls.length < 4) return <Artwork src={urls[0] ?? null} size={size} className={className} rounded={rounded} sizes="256px" dataAttrs={dataAttrs} />;
  const half = (size >= 256 ? size / 2 : size) as ArtworkSize;
  return (
    <div className={cn("relative grid shrink-0 grid-cols-2 grid-rows-2 overflow-hidden bg-muted", rounded, className)} aria-hidden {...dataAttrs}>
      {urls.slice(0, 4).map((url, i) => (
        <div key={`${url}-${i}`} className="relative">
          <Image src={artworkUrl(url, half) ?? url} alt="" fill sizes="128px" unoptimized className="object-cover" />
        </div>
      ))}
    </div>
  );
}

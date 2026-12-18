"use client";

/**
 * Sonara Insights (Phase 43), W5: a card's picture as the server draws it (the file people download and others get), with the
 * same thing as text behind "As text". A picture that comes as a file is shown through an object URL.
 */
import { useEffect, useState, type ReactNode } from "react";
import { Skeleton } from "@/components/ui/skeleton";
import type { CardContent, CardDesign, CardPictures } from "@/lib/insights/w5/types";
import { FORMATS } from "@/lib/insights/w5/words";
import { cn } from "@/lib/utils";
import { cardAlt, CardText } from "./card-text";

/** An address for a file that is in memory; null until it's there. */
export function useObjectUrl(blob: Blob | null | undefined): string | null {
  const [url, setUrl] = useState<{ blob: Blob; url: string } | null>(null);
  useEffect(() => {
    if (!blob) return;
    const made = URL.createObjectURL(blob);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the address exists only once this ran, and goes with it
    setUrl({ blob, url: made });
    return () => URL.revokeObjectURL(made);
  }, [blob]);
  return url && url.blob === blob ? url.url : null;
}

/** How wide a card of each format is drawn at most, so a tall one fits on a screen. */
const WIDTHS = { story: "max-w-64", square: "max-w-md", wide: "max-w-2xl" } as const;

export function CardPictureView({
  src,
  content,
  pictures,
  design,
  busy,
  problem,
  className,
}: {
  /** The picture's address; null while it's being drawn. */
  src: string | null;
  content: CardContent;
  pictures: CardPictures;
  design: Pick<CardDesign, "format">;
  /** A newer one is on its way. */
  busy?: boolean;
  /** Instead of the picture: why there is none. */
  problem?: ReactNode;
  className?: string;
}) {
  const { width, height } = FORMATS[design.format];
  return (
    <figure className={cn("grid min-w-0 gap-3", className)} data-testid="card-picture">
      <div className={cn("w-full overflow-hidden rounded-xl border bg-muted", WIDTHS[design.format])} style={{ aspectRatio: `${width} / ${height}` }} aria-busy={busy || !src || undefined}>
        {problem ? (
          <div className="grid size-full place-items-center p-4 text-center text-sm text-muted-foreground">{problem}</div>
        ) : src ? (
          // eslint-disable-next-line @next/next/no-img-element -- drawn by the server in the size it's shown in
          <img src={src} alt={cardAlt(content)} width={width} height={height} className={cn("size-full transition-opacity motion-reduce:transition-none", busy && "opacity-60")} />
        ) : (
          <Skeleton className="size-full rounded-none" />
        )}
      </div>
      <figcaption>
        <details>
          <summary className="w-fit cursor-pointer rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">As text</summary>
          <CardText content={content} pictures={pictures} className="pt-3" />
        </details>
      </figcaption>
    </figure>
  );
}

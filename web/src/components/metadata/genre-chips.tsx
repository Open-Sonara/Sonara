import Link from "next/link";
import type { GenreRef } from "@/lib/api/types";
import { cn } from "@/lib/utils";

/** Genre names linking to their browse pages. */
export function GenreChips({ genres, max = 4, className, size = "sm" }: { genres: Pick<GenreRef, "id" | "name">[]; max?: number; className?: string; size?: "xs" | "sm" }) {
  if (genres.length === 0) return null;
  const shown = genres.slice(0, max);
  const more = genres.length - shown.length;
  return (
    <ul className={cn("flex min-w-0 flex-wrap items-center gap-1", className)} aria-label="Genres">
      {shown.map((genre) => (
        <li key={genre.id} className="min-w-0">
          <Link
            href={`/genres/${genre.id}`}
            onClick={(e) => e.stopPropagation()}
            onDoubleClick={(e) => e.stopPropagation()}
            className={cn(
              "inline-flex max-w-full items-center truncate rounded-full border bg-background/50 font-medium text-muted-foreground outline-none transition-colors duration-150 hover:border-foreground/30 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring",
              size === "xs" ? "h-5 px-1.5 text-[0.65rem]" : "h-6 px-2 text-xs",
            )}
          >
            {genre.name}
          </Link>
        </li>
      ))}
      {more > 0 && <li className="text-xs text-muted-foreground">+{more}</li>}
    </ul>
  );
}

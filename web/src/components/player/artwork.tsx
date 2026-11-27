import Image from "next/image";
import { Disc3 } from "lucide-react";
import { cn } from "@/lib/utils";

/** Track artwork, or a quiet placeholder tile when there is none. */
export function Artwork({
  src,
  className,
  sizes = "56px",
  rounded = "rounded-md",
}: {
  src: string | null | undefined;
  className?: string;
  sizes?: string;
  rounded?: string;
}) {
  return (
    <div className={cn("relative shrink-0 overflow-hidden bg-muted", rounded, className)}>
      {src ? (
        // Artwork is served by the API behind the session cookie, so it is not optimised by Next.
        <Image src={src} alt="" fill sizes={sizes} unoptimized className="object-cover" />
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

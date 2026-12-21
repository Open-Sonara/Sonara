"use client";

import { Waves } from "lucide-react";
import Image from "next/image";
import { useState } from "react";
import { cn } from "@/lib/utils";

/** A preset's still picture, or a quiet tile when there is none, or it can't be loaded. */
export function PresetPicture({ url, sizes = "64px", className }: { url: string | null; sizes?: string; className?: string }) {
  const [missing, setMissing] = useState<string | null>(null);
  return (
    <div className={cn("relative aspect-video shrink-0 overflow-hidden rounded-lg bg-muted", className)}>
      {url && url !== missing ? (
        // Behind the session cookie, or a small file that comes with Sonara: not optimised by Next.
        <Image src={url} alt="" fill unoptimized sizes={sizes} className="object-cover" onError={() => setMissing(url)} />
      ) : (
        <div aria-hidden className="grid size-full place-items-center text-muted-foreground">
          <Waves className="size-1/2 max-h-8 max-w-8" strokeWidth={1.5} />
        </div>
      )}
    </div>
  );
}

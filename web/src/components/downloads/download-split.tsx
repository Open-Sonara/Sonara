"use client";

import Link from "next/link";
import { Scissors } from "lucide-react";
import type { Download } from "@/lib/api/types";
import { splitSummary, type DownloadSplit } from "@/lib/compilations/split";
import { cn } from "@/lib/utils";

/** Phase 35: how far splitting a downloaded album or mix into tracks got, with a link to its import. */
export function DownloadSplitLine({ split, state }: { split: DownloadSplit; state: Download["state"] }) {
  const review = split.state === "review";
  const problem = split.state === "failed";
  return (
    <p className={cn("flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs", review ? "text-warning" : problem ? "text-destructive" : "text-muted-foreground")} data-testid="download-split-state" data-state={split.state}>
      <Scissors className="size-3.5 shrink-0" aria-hidden />
      <span className="min-w-0">{splitSummary(split, state)}</span>
      {split.import_id && (
        <Link href={`/compilations/${split.import_id}`} className="inline-flex min-h-6 items-center font-medium text-foreground underline underline-offset-4 outline-none hover:text-brand-text focus-visible:ring-2 focus-visible:ring-ring">
          {review ? "Review the tracks" : "Open the split"}
        </Link>
      )}
    </p>
  );
}

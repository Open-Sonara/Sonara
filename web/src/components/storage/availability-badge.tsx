"use client";

import { Archive, CloudOff } from "lucide-react";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { availabilityMark } from "@/lib/storage/availability";
import type { Availability } from "@/lib/storage/types";

/**
 * Phase 31: a track row's marker when its file can't be read now ("Unavailable") or must be restored first
 * ("Archived"). Nothing for every other state, and nothing on servers that store everything locally.
 */
export function AvailabilityBadge({ availability }: { availability: Availability | undefined }) {
  const mark = availabilityMark(availability);
  if (!mark) return null;
  const Icon = mark.kind === "archived" ? Archive : CloudOff;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          tabIndex={0}
          data-testid="availability-mark"
          data-availability={mark.kind}
          className="inline-flex shrink-0 items-center gap-1 rounded-full border px-1.5 py-px text-[0.625rem] font-medium tracking-wide text-muted-foreground uppercase outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <Icon className="size-3" aria-hidden />
          {mark.kind === "archived" ? "Archived" : "Unavailable"}
        </span>
      </TooltipTrigger>
      <TooltipContent>{mark.tooltip}</TooltipContent>
    </Tooltip>
  );
}

"use client";

import { CircleCheck } from "lucide-react";
import Link from "next/link";
import { useId } from "react";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import type { InSonara } from "@/lib/api/types";
import { inSonaraLink } from "@/lib/integrations/in-sonara";

/** "Imported as Road trip" (or "Monitored as …", "Import not finished: …") under a listed playlist already in Sonara. */
export function InSonaraNote({ value }: { value: InSonara }) {
  const { prefix, href } = inSonaraLink(value);
  return (
    <span className="flex min-w-0 items-start gap-1 text-xs text-muted-foreground" data-testid="in-sonara" data-status={value.status}>
      <CircleCheck className="mt-px size-3.5 shrink-0" aria-hidden />
      {/* Wraps instead of truncating, so the link's focus ring isn't clipped. */}
      <span className="min-w-0 break-words">
        {prefix}{" "}
        <Link href={href} className="rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring">
          {value.name}
        </Link>
      </span>
    </span>
  );
}

/** Shows the playlists already imported or monitored, which the list hides by default; with how many there are. */
export function ShowImportedSwitch({ count, checked, onCheckedChange }: { count: number; checked: boolean; onCheckedChange: (checked: boolean) => void }) {
  const id = useId();
  return (
    <div className="flex min-h-9 items-center gap-2.5 px-1" data-testid="show-imported">
      <Switch id={id} checked={checked} onCheckedChange={onCheckedChange} />
      <Label htmlFor={id} className="text-sm font-normal">
        Show imported playlists ({count.toLocaleString("en-US")})
      </Label>
    </div>
  );
}

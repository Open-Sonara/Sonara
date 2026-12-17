"use client";

/**
 * Sonara Blend (Phase 42): small pieces every Blend page shares: the cover, the status badge, what is shown while Blend is
 * off or not for this account, and the link row of the center and of a Blend.
 */
import { Blend as BlendIcon, PowerOff } from "lucide-react";
import Link from "next/link";
import { Artwork, Mosaic } from "@/components/player/artwork";
import { EmptyState } from "@/components/ui/states";
import { type Tone, ToneBadge } from "@/components/ui/tone-badge";
import type { Blend, BlendStatus } from "@/lib/blend/types";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { cn } from "@/lib/utils";

/** A Blend's cover: its own, else a mosaic of the albums in its playlist, else a plain tile. Decorative. */
export function BlendCover({ blend, className, size = 64 }: { blend: Pick<Blend, "artwork_url" | "cover_urls">; className?: string; size?: 64 | 256 | 512 }) {
  if (blend.artwork_url) return <Artwork src={blend.artwork_url} size={size} className={className} rounded="rounded-lg" sizes="160px" />;
  if (blend.cover_urls.length > 0) return <Mosaic urls={blend.cover_urls} className={className} rounded="rounded-lg" size={size} />;
  return (
    <span aria-hidden className={cn("grid shrink-0 place-items-center rounded-lg bg-muted text-muted-foreground", className)}>
      <BlendIcon className="size-1/2" strokeWidth={1.5} />
    </span>
  );
}

const STATUS_TONES: Record<BlendStatus, Tone> = { active: "good", paused: "warning", archived: "neutral", expired: "neutral" };

/** The status in the server's words (nothing while those load). */
export function BlendStatusBadge({ status }: { status: BlendStatus }) {
  const label = labelOf(useBlendOptions().data?.statuses, status);
  return label ? <ToneBadge tone={STATUS_TONES[status]}>{label}</ToneBadge> : null;
}

/** Instead of a Blend page while the server has Blend turned off (409 `blends_disabled`). */
export function BlendsOff() {
  return (
    <EmptyState
      icon={PowerOff}
      title="Blend is turned off on this server"
      description="An administrator can turn it on again in the server settings. Nothing was deleted."
      className="mt-2"
    />
  );
}

/** Instead of the center for people without `library.stream`. */
export function BlendsAccessNeeded() {
  return (
    <EmptyState
      icon={BlendIcon}
      title="Blends aren’t available for your account"
      description="Blends need the library.stream permission. Ask an administrator to add it to your role."
      className="mt-6"
    />
  );
}

/** A row of page links that scrolls sideways on small screens. Nothing for a single page. */
export function BlendLinks({ label, links, active }: { label: string; links: { href: string; label: string }[]; active: string | null }) {
  if (links.length < 2) return null;
  return (
    <nav aria-label={label} className="min-w-0 border-b">
      <ul className="scrollbar-thin -mx-4 flex gap-1 overflow-x-auto px-4 pb-2 md:mx-0 md:px-0">
        {links.map((l) => (
          <li key={l.href}>
            <Link
              href={l.href}
              aria-current={l.href === active ? "page" : undefined}
              className={cn(
                "flex h-9 shrink-0 items-center rounded-lg px-3 text-sm font-medium whitespace-nowrap outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
                l.href === active ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
              )}
            >
              {l.label}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}

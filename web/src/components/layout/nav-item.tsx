"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { isAvailable, phaseLabel, type Feature } from "@/lib/features";
import { cn } from "@/lib/utils";

export function isActivePath(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}

/** Small "Soon" pill for features that are not in this build. */
export function SoonBadge({ className }: { className?: string }) {
  return (
    <span
      aria-hidden
      className={cn(
        "rounded-full border border-border px-1.5 py-px text-[0.625rem] font-medium uppercase tracking-wide text-muted-foreground",
        className,
      )}
    >
      Soon
    </span>
  );
}

/**
 * Sidebar entry. Available features navigate normally; unavailable ones are
 * dimmed, carry a "Soon" badge and a tooltip with the delivering phase, and
 * lead to an honest "not available yet" page.
 */
export function NavItem({ feature, onNavigate }: { feature: Feature; onNavigate?: () => void }) {
  const pathname = usePathname();
  const active = isActivePath(pathname, feature.href);
  const Icon = feature.icon;
  const available = isAvailable(feature);

  const link = (
    <Link
      href={feature.href}
      onClick={onNavigate}
      aria-current={active ? "page" : undefined}
      className={cn(
        "group relative flex h-9 items-center gap-3 rounded-lg px-3 text-sm font-medium outline-none transition-colors duration-150",
        "focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-sidebar",
        available
          ? "text-sidebar-foreground/85 hover:bg-sidebar-accent hover:text-sidebar-foreground"
          : "text-muted-foreground hover:bg-sidebar-accent/60",
        active && "bg-sidebar-accent text-sidebar-foreground",
      )}
    >
      {active && <span aria-hidden className="absolute inset-y-2 left-0 w-0.5 rounded-full bg-brand" />}
      <Icon
        aria-hidden
        className={cn("size-[1.1rem] shrink-0", available ? (active ? "text-brand" : "") : "opacity-50")}
      />
      <span className="truncate">{feature.label}</span>
      {!available && feature.phase !== null && (
        <>
          <SoonBadge className="ml-auto" />
          <span className="sr-only">, not available yet: {phaseLabel(feature.phase).toLowerCase()}</span>
        </>
      )}
    </Link>
  );

  if (available || feature.phase === null) return link;

  return (
    <Tooltip>
      <TooltipTrigger asChild>{link}</TooltipTrigger>
      <TooltipContent side="right" sideOffset={8}>
        {phaseLabel(feature.phase)}
      </TooltipContent>
    </Tooltip>
  );
}

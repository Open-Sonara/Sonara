"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { UserRound } from "lucide-react";
import { FEATURES, isAvailable, phaseLabel, type Feature } from "@/lib/features";
import { cn } from "@/lib/utils";
import { isActivePath } from "./nav-item";

const PROFILE_TAB: Feature = {
  key: "settings",
  label: "Profile",
  href: "/settings/profile",
  icon: UserRound,
  phase: null,
  description: "",
};

const TABS: Feature[] = [FEATURES.home, FEATURES.search, { ...FEATURES.library, label: "Library" }, FEATURES.playlists, PROFILE_TAB];

/** Bottom navigation for narrow screens (< 768px). */
export function MobileTabBar({ className }: { className?: string }) {
  const pathname = usePathname();
  return (
    <nav aria-label="Main" className={cn("border-t border-sidebar-border bg-sidebar pb-safe", className)} data-testid="mobile-tab-bar">
      <ul className="grid grid-cols-5">
        {TABS.map((tab) => {
          const active = tab === PROFILE_TAB ? pathname.startsWith("/settings") : isActivePath(pathname, tab.href);
          const available = isAvailable(tab);
          const Icon = tab.icon;
          return (
            <li key={tab.label}>
              <Link
                href={tab.href}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "relative flex h-14 flex-col items-center justify-center gap-1 text-[0.68rem] font-medium outline-none transition-colors duration-150 focus-visible:bg-sidebar-accent",
                  active ? "text-foreground" : "text-muted-foreground",
                )}
              >
                <span className="relative">
                  <Icon aria-hidden className={cn("size-5", active && "text-brand", !available && "opacity-50")} />
                  {!available && (
                    <span aria-hidden className="absolute -right-1.5 -top-1 size-1.5 rounded-full bg-muted-foreground" />
                  )}
                </span>
                <span className={cn(!available && "opacity-80")}>{tab.label}</span>
                {!available && tab.phase !== null && (
                  <span className="sr-only">, not available yet: {phaseLabel(tab.phase).toLowerCase()}</span>
                )}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

"use client";

import { BarChart3, Compass, Gift, History, Home, Library, ListMusic, Search, Wrench, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useStatisticsPlace } from "@/lib/insights/use-place";
import { cn } from "@/lib/utils";
import { usePanels } from "@/lib/workspace/use-workspace";
import { MOBILE_TABS, mobileTabs } from "@/lib/workspace/workspace";
import { useUiStore } from "@/stores/ui-store";
import { isActivePath } from "./nav-item";

const ICONS: Record<string, LucideIcon> = { home: Home, search: Search, discover: Compass, library: Library, now_playing: ListMusic, rewind: Gift, statistics: BarChart3, history: History, management: Wrench };

/** Bottom navigation for phones, from your chosen tabs (Settings → Sidebar and layout). */
export function MobileTabBar({ className }: { className?: string }) {
  const pathname = usePathname();
  const tabs = mobileTabs(usePanels().mobile_nav?.tabs);
  const statistics = useStatisticsPlace(); // Phase 43: Insights, or Statistics while it's off
  const openPlayer = useUiStore((s) => s.setFullScreenPlayerOpen);
  const cls = (active: boolean) =>
    cn("relative flex h-14 w-full flex-col items-center justify-center gap-1 text-[0.68rem] font-medium outline-none transition-colors duration-150 focus-visible:bg-sidebar-accent", active ? "text-foreground" : "text-muted-foreground");
  return (
    <nav aria-label="Tabs" className={cn("border-t border-sidebar-border bg-sidebar pb-safe", className)} data-testid="mobile-tab-bar">
      <ul className="grid" style={{ gridTemplateColumns: `repeat(${tabs.length}, minmax(0, 1fr))` }}>
        {tabs.map((id) => {
          const tab = id === "statistics" ? statistics : MOBILE_TABS[id];
          const Icon = ICONS[id] ?? Home;
          const active = tab.href !== null && (tab.href === "/" ? pathname === "/" : isActivePath(pathname, tab.href));
          return (
            <li key={id}>
              {tab.href ? (
                <Link href={tab.href} aria-current={active ? "page" : undefined} className={cls(active)}>
                  <Icon aria-hidden className={cn("size-5", active && "text-brand")} />
                  <span>{tab.label}</span>
                </Link>
              ) : (
                <button type="button" className={cls(false)} onClick={() => openPlayer(true)}>
                  <Icon aria-hidden className="size-5" />
                  <span>{tab.label}</span>
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

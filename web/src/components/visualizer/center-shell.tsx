"use client";

/**
 * Sonara Visualizer (Phase 44): the frame of the center's pages: title, the list of pages (a vertical list when the page has room,
 * scrolling chips otherwise), and what is shown while the Visualizer is off or somebody may not use it. The pages come from
 * `lib/viz-app/nav.ts` and are listed only once they work and the person may open them. Nothing of the engine is loaded here.
 */
import Link from "next/link";
import { usePathname } from "next/navigation";
import { type ReactNode, useEffect, useRef } from "react";
import { PageHeader } from "@/components/layout/page-header";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { cn } from "@/lib/utils";
import { activeVizPage, canOpenVizPage, canUseVisualizer, visibleVizPages, VIZ_SETTINGS, type VizPage, vizBuilt } from "@/lib/viz-app/nav";
import { useVizCapabilities, useVizSettings, vizIsOn } from "@/lib/viz-app/use-visualizer";
import { VisualizerAccessNeeded, VisualizerOff } from "./parts";

function PageLink({ page, active }: { page: VizPage; active: boolean }) {
  return (
    <Link
      href={page.href}
      aria-current={active ? "page" : undefined}
      className={cn(
        "flex h-9 shrink-0 items-center rounded-lg px-3 text-sm font-medium whitespace-nowrap outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
        active ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
      )}
    >
      {page.label}
    </Link>
  );
}

/** The list of pages; nothing while there is only one. */
function CenterNav({ pages }: { pages: VizPage[] }) {
  const active = activeVizPage(usePathname())?.key;
  const chips = useRef<HTMLUListElement>(null);
  // On a phone the chips scroll; the page somebody is on is always among the ones they see.
  useEffect(() => {
    const list = chips.current;
    const on = list?.querySelector<HTMLElement>("[aria-current=page]");
    if (!list || !on) return;
    const [row, chip] = [list.getBoundingClientRect(), on.getBoundingClientRect()];
    list.scrollLeft += chip.left - row.left - (row.width - chip.width) / 2;
  }, [active]);
  const links = pages.map((p) => (
    <li key={p.key}>
      <PageLink page={p} active={p.key === active} />
    </li>
  ));
  return (
    <nav aria-label="Visualizer" className="min-w-0">
      <ul ref={chips} className="scrollbar-thin -mx-4 flex gap-1 overflow-x-auto px-4 pb-2 @3xl:hidden">
        {links}
      </ul>
      <ul className="hidden gap-0.5 @3xl:grid">{links}</ul>
    </nav>
  );
}

/** The page, or why there is none. `/visualizer/settings` is there also while it's off: it has the switch. */
function Content({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const user = useCurrentUser();
  const page = activeVizPage(pathname);
  const settings = useVizSettings();
  const on = vizIsOn(settings.data);
  const capabilities = useVizCapabilities(on === true);
  if (page?.key === "settings" && vizBuilt("settings")) return children;
  // Administrators set lights up while the Visualizer or the lights are off (the server allows it); the page says what's off.
  if (page?.key === "lights" && vizBuilt("lights") && hasPermission(user, "system.manage")) return children;
  if (settings.isPending)
    return (
      <LoadingRegion label="Loading the visualizer">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (!settings.data) return <ErrorState error={settings.error} title="Couldn’t load the visualizer" onRetry={() => void settings.refetch()} />;
  if (!on) return <VisualizerOff by={settings.data.server_enabled ? "person" : "server"} />;
  if (page && vizBuilt(page.key) && !(page.part && capabilities.isPending) && !canOpenVizPage(user, page.key, capabilities.data)) return <VisualizerAccessNeeded page lights={page.key === "lights"} />;
  return children;
}

export function VisualizerCenterShell({ children }: { children: ReactNode }) {
  const user = useCurrentUser();
  const pathname = usePathname();
  const allowed = canUseVisualizer(user);
  const settings = useVizSettings(allowed);
  const on = vizIsOn(settings.data) === true;
  const capabilities = useVizCapabilities(allowed && on);
  if (!allowed)
    return (
      <div className="pt-4 md:pt-6">
        <VisualizerAccessNeeded />
      </div>
    );
  // The preset editor is a wide page of its own: no title or list of pages around it.
  if (activeVizPage(pathname)?.key === "editor")
    return (
      <div className="grid min-w-0 pt-3 md:pt-4" data-testid="viz-shell">
        <Content>{children}</Content>
      </div>
    );
  // While it's off only the page with the switch works.
  const pages = visibleVizPages(user, capabilities.data).filter((p) => on || p.href === VIZ_SETTINGS);
  const listed = pages.length > 1;
  return (
    // The list goes beside the page only when the page has room for both (the library's panel takes some of the screen).
    <div className="@container grid min-w-0 gap-4 pt-4 md:pt-6" data-testid="viz-shell">
      <PageHeader title="Visualizer" description="Moving pictures that follow the music you play." className="pb-0" />
      <div className={cn("grid min-w-0 grid-cols-1 gap-6", listed && "@3xl:grid-cols-[11rem_minmax(0,1fr)] @3xl:gap-10")}>
        {listed && <CenterNav pages={pages} />}
        <div className="grid min-w-0 content-start gap-6">
          <Content>{children}</Content>
        </div>
      </div>
    </div>
  );
}

"use client";

import { Heart, PanelLeftClose, PanelLeftOpen } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { SonaraLogo, SonaraMark } from "@/components/layout/logo";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import type { LibraryEntry } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { usePlaylistsIndex } from "@/lib/library/use-playlists";
import { cn } from "@/lib/utils";
import { activeNavKey, nextFocusIndex, simpleNavItems, simplePlaylists } from "@/lib/workspace/simple";
import { LIBRARY_KEY, useLayout, useLibraryEntries } from "@/lib/workspace/use-workspace";
import { entryHref, MODE_WIDTHS } from "@/lib/workspace/workspace";
import { EntryMenu, RemoveEntryDialog } from "./library-sidebar";
import { SidebarResizeHandle, useSidebarResize } from "./sidebar-resize";
import { ThemeAreaBackground } from "@/components/layout/theme-bridge";

/**
 * The simple sidebar style (`left.style: "simple"`): the logo, the main pages with icons, and then the playlists as
 * a plain list of names: Liked Songs first, then the rest by name. Collapsed, it keeps only the icons.
 */
export function SimpleSidebar() {
  const pathname = usePathname();
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const { layout, update } = useLayout();
  const resize = useSidebarResize();
  const aside = useRef<HTMLElement>(null);
  const collapsed = layout.left.mode === "collapsed";
  const nav = simpleNavItems(user);
  const active = activeNavKey(nav, pathname);
  // Playlists created, renamed or deleted elsewhere show up here too.
  const playlistsVersion = usePlaylistsIndex().dataUpdatedAt;
  useEffect(() => {
    void queryClient.invalidateQueries({ queryKey: LIBRARY_KEY });
  }, [playlistsVersion, queryClient]);
  const library = useLibraryEntries("playlists", "alphabetical", "");
  const playlists = simplePlaylists(library.data?.items ?? []);
  const [menuKey, setMenuKey] = useState<string | null>(null);
  const [removing, setRemoving] = useState<LibraryEntry | null>(null);

  // Up/Down, Home and End move between the links; Tab works as usual.
  const onKeyDown = (e: KeyboardEvent<HTMLElement>) => {
    if (!(e.target instanceof HTMLElement) || !e.target.matches("[data-sidebar-link]")) return;
    const links = Array.from(aside.current?.querySelectorAll<HTMLElement>("[data-sidebar-link]") ?? []);
    const next = nextFocusIndex(e.key, links.indexOf(e.target), links.length);
    if (next === null) return;
    e.preventDefault();
    links[next]?.focus();
  };

  const itemClass = (on: boolean) =>
    cn(
      "flex min-w-0 items-center gap-3 rounded-lg px-3 text-sm outline-none transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-ring",
      on ? "bg-sidebar-accent font-medium text-sidebar-foreground" : "text-sidebar-foreground/80 hover:bg-sidebar-accent/70 hover:text-sidebar-foreground",
    );

  return (
    <aside
      ref={aside}
      aria-label="Sidebar"
      onKeyDown={onKeyDown}
      className="relative isolate flex min-h-0 shrink-0 flex-col border-r border-sidebar-border bg-sidebar"
      style={{ width: collapsed ? MODE_WIDTHS.collapsed : resize.width }}
      data-testid="simple-sidebar"
      data-mode={collapsed ? "collapsed" : "open"}
      data-app-sidebar
    >
      <ThemeAreaBackground area="sidebar" />
      <div className={cn("flex items-center gap-1 px-3 pt-4 pb-3", collapsed ? "flex-col gap-3" : "justify-between")}>
        <Link href="/" aria-label="Sonara home" className="rounded-md px-1 outline-none focus-visible:ring-2 focus-visible:ring-ring">
          {collapsed ? <SonaraMark className="size-6" /> : <SonaraLogo markClassName="size-6" className="[&>span]:text-lg" />}
        </Link>
        <Button
          size="icon-sm"
          variant="ghost"
          className="text-muted-foreground"
          aria-label={collapsed ? "Expand the sidebar" : "Collapse the sidebar"}
          onClick={() => update({ left: collapsed ? { mode: "standard", width: MODE_WIDTHS.compact } : { mode: "collapsed", width: MODE_WIDTHS.collapsed } }, { delay: 0 })}
          data-testid="simple-sidebar-collapse"
        >
          {collapsed ? <PanelLeftOpen aria-hidden /> : <PanelLeftClose aria-hidden />}
        </Button>
      </div>
      <nav aria-label="Main" className="shrink-0 px-2">
        <ul className="grid gap-0.5" data-testid="simple-nav">
          {nav.map((item) => {
            const on = item.key === active;
            const Icon = item.icon;
            return (
              <li key={item.key}>
                <Link
                  href={item.href}
                  aria-current={on ? "page" : undefined}
                  aria-label={collapsed ? item.label : undefined}
                  title={collapsed ? item.label : undefined}
                  className={cn(itemClass(on), "h-10", collapsed && "justify-center px-0")}
                  data-sidebar-link
                >
                  <Icon aria-hidden className={cn("size-[1.15rem] shrink-0", on && "text-brand")} data-nav-icon={collapsed ? undefined : ""} />
                  {!collapsed && <span className="truncate">{item.label}</span>}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      {collapsed ? (
        <div className="mt-2 grid justify-center px-2">
          {playlists[0]?.kind === "liked" && (
            <Link
              href="/liked"
              aria-label="Liked Songs"
              title="Liked Songs"
              aria-current={pathname === "/liked" ? "page" : undefined}
              className={cn(itemClass(pathname === "/liked"), "h-10 w-12 justify-center px-0")}
              data-sidebar-link
            >
              <Heart aria-hidden className="size-[1.15rem]" />
            </Link>
          )}
        </div>
      ) : (
        <section aria-labelledby="simple-playlists-title" className="mt-5 flex min-h-0 flex-1 flex-col">
          <h2 id="simple-playlists-title" className="px-5 pb-1.5 text-xs font-medium tracking-wide text-muted-foreground uppercase">
            Playlists
          </h2>
          <div className="scrollbar-thin min-h-0 flex-1 overflow-y-auto px-2 pb-3">
            {library.isPending ? (
              <div className="grid gap-1.5 px-1 pt-1">
                {[0, 1, 2, 3].map((i) => (
                  <Skeleton key={i} className="h-7" />
                ))}
              </div>
            ) : library.isError ? (
              <ErrorState error={library.error} title="Couldn’t load your playlists" onRetry={() => void library.refetch()} />
            ) : playlists.length === 0 ? (
              <p className="px-3 py-1 text-sm text-muted-foreground">No playlists yet.</p>
            ) : (
              <ul className="grid gap-px" data-testid="simple-playlists">
                {playlists.map((entry) => {
                  const href = entryHref(entry);
                  const on = href !== null && pathname === href;
                  return (
                    <li
                      key={entry.key}
                      className="group flex min-w-0 items-center rounded-lg"
                      onContextMenu={(e) => {
                        if (entry.actions.length === 0) return;
                        e.preventDefault();
                        setMenuKey(entry.key);
                      }}
                      data-testid="simple-playlist"
                      data-key={entry.key}
                    >
                      {href && (
                        <Link
                          href={href}
                          aria-current={on ? "page" : undefined}
                          className={cn(itemClass(on), "h-8 flex-1")}
                          onKeyDown={(e) => {
                            if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) {
                              e.preventDefault();
                              setMenuKey(entry.key);
                            }
                          }}
                          data-sidebar-link
                        >
                          <span className="truncate">{entry.title}</span>
                        </Link>
                      )}
                      {entry.actions.length > 0 && (
                        <EntryMenu
                          entry={entry}
                          items={playlists}
                          canReorder={false}
                          onMove={() => undefined}
                          onRemove={setRemoving}
                          onMoveToFolder={() => undefined}
                          open={menuKey === entry.key}
                          onOpenChange={(o) => setMenuKey(o ? entry.key : null)}
                          narrow={false}
                        />
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </section>
      )}
      <SidebarResizeHandle label="Resize the sidebar" width={collapsed ? MODE_WIDTHS.collapsed : resize.width} handlers={resize.handlers} testId="simple-sidebar-resize" />
      <RemoveEntryDialog entry={removing} onClose={() => setRemoving(null)} />
    </aside>
  );
}

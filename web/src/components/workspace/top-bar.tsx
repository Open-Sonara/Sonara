"use client";

import { ChevronLeft, ChevronRight, Compass, Home, MonitorSpeaker, Search } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { ActivityButton } from "@/components/activity/activity-button";
import { useRemoteDevice } from "@/components/connect/use-remote";
import { SonaraLogo } from "@/components/layout/logo";
import { UserMenu } from "@/components/layout/user-menu";
import { NotificationBell } from "@/components/notifications/notification-center";
import { IdentifySongButton, IdentifySongDialog } from "@/components/recognition/identify-song";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useLayout, usePanels } from "@/lib/workspace/use-workspace";
import { sidebarStyle } from "@/lib/workspace/workspace";

/**
 * The global bar: home, history, search (with "Identify a song" beside it), discover, the active device,
 * background activity (downloads, scans, imports…), notifications and the profile menu. On phones the search field becomes an icon, and the microphone sits next to it.
 */
export function WorkspaceTopBar() {
  const router = useRouter();
  const pathname = usePathname();
  const panels = usePanels();
  // The simple sidebar shows the logo itself.
  const simple = sidebarStyle(useLayout().layout) === "simple";
  const remote = useRemoteDevice();
  const [q, setQ] = useState("");
  const [identifying, setIdentifying] = useState(false);
  const showDevice = panels.top_nav?.show_device_indicator !== false;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    router.push(q.trim() ? `/search?q=${encodeURIComponent(q.trim())}` : "/search");
  };
  const iconLink = (href: string, label: string, Icon: typeof Home) => (
    <Button asChild size="icon" variant="ghost" className={cn("rounded-full", pathname === href && "bg-accent text-foreground")}>
      <Link href={href} aria-label={label} aria-current={pathname === href ? "page" : undefined}>
        <Icon aria-hidden />
      </Link>
    </Button>
  );
  return (
    <header className="flex h-14 shrink-0 items-center gap-1 border-b border-sidebar-border bg-sidebar px-2 md:gap-2 md:px-3" data-testid="top-bar">
      <Link href="/" aria-label="Sonara home" className={cn("hidden shrink-0 rounded-md px-2 outline-none focus-visible:ring-2 focus-visible:ring-ring", simple ? "md:hidden" : "lg:block")}>
        <SonaraLogo markClassName="size-5" />
      </Link>
      <nav aria-label="Main" className="flex shrink-0 items-center gap-0.5">
        <Button size="icon" variant="ghost" className="hidden rounded-full md:inline-flex" aria-label="Back" onClick={() => router.back()}>
          <ChevronLeft aria-hidden />
        </Button>
        <Button size="icon" variant="ghost" className="hidden rounded-full md:inline-flex" aria-label="Forward" onClick={() => router.forward()}>
          <ChevronRight aria-hidden />
        </Button>
        {iconLink("/", "Home", Home)}
      </nav>
      <form role="search" onSubmit={submit} className="relative mx-auto hidden w-full max-w-md min-w-0 md:block">
        <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <input
          type="search"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onFocus={() => pathname !== "/search" && router.prefetch("/search")}
          placeholder="What do you want to play?"
          aria-label="Search"
          className="h-10 w-full rounded-full border bg-background/60 pr-11 pl-9 text-sm outline-none placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring"
          data-testid="top-search"
        />
        <IdentifySongButton onClick={() => setIdentifying(true)} className="absolute inset-y-0 right-1 my-auto text-muted-foreground hover:text-foreground" />
      </form>
      <div className="ml-auto flex shrink-0 items-center gap-0.5 md:ml-0">
        <span className="md:hidden">{iconLink("/search", "Search", Search)}</span>
        <IdentifySongButton onClick={() => setIdentifying(true)} className="md:hidden" />
        {iconLink("/discover", "Discover", Compass)}
        {showDevice && remote && (
          <span className="hidden max-w-40 items-center gap-1.5 truncate rounded-full bg-brand/15 px-3 py-1 text-xs font-medium text-brand-text md:flex" data-testid="top-device">
            <MonitorSpeaker className="size-3.5 shrink-0" aria-hidden />
            <span className="truncate">Playing on {remote.name}</span>
          </span>
        )}
        <ActivityButton />
        <NotificationBell />
        <UserMenu />
      </div>
      <IdentifySongDialog open={identifying} onOpenChange={setIdentifying} />
    </header>
  );
}

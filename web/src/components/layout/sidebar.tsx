"use client";

import Link from "next/link";
import type { KeyboardEvent } from "react";
import { FEATURES, SIDEBAR_LIBRARY, SIDEBAR_MANAGE, SIDEBAR_PRIMARY, type FeatureKey } from "@/lib/features";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { cn } from "@/lib/utils";
import { SonaraLogo } from "./logo";
import { NavItem } from "./nav-item";
import { SidebarPlaylists } from "@/components/playlists/sidebar-playlists";

/** ArrowUp/ArrowDown/Home/End move focus between sidebar links. */
function onNavKeyDown(event: KeyboardEvent<HTMLElement>) {
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
  const links = Array.from(event.currentTarget.querySelectorAll<HTMLAnchorElement>("a[href]"));
  const index = links.indexOf(document.activeElement as HTMLAnchorElement);
  if (index === -1) return;
  event.preventDefault();
  const next =
    event.key === "Home" ? 0
    : event.key === "End" ? links.length - 1
    : event.key === "ArrowDown" ? (index + 1) % links.length
    : (index - 1 + links.length) % links.length;
  links[next]?.focus();
}

function NavGroup({ label, items }: { label?: string; items: FeatureKey[] }) {
  const { user } = useAuth();
  const visible = items.filter((key) => {
    const permission = FEATURES[key].permission;
    return !permission || hasPermission(user, permission);
  });
  if (visible.length === 0) return null;
  return (
    <div className="grid gap-0.5">
      {label && (
        <p className="px-3 pb-1 pt-4 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
          {label}
        </p>
      )}
      <ul className="grid gap-0.5">
        {visible.map((key) => (
          <li key={key}>
            <NavItem feature={FEATURES[key]} />
          </li>
        ))}
      </ul>
    </div>
  );
}

export function Sidebar({ className }: { className?: string }) {
  return (
    <aside className={cn("flex w-64 shrink-0 flex-col border-r border-sidebar-border bg-sidebar", className)}>
      <div className="flex h-16 items-center px-5">
        <Link
          href="/"
          className="rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-sidebar"
          aria-label="Sonara home"
        >
          <SonaraLogo />
        </Link>
      </div>
      <div className="scrollbar-thin flex min-h-0 flex-1 flex-col overflow-y-auto px-3 pb-4">
        <nav aria-label="Main" onKeyDown={onNavKeyDown}>
          <NavGroup items={SIDEBAR_PRIMARY} />
          <NavGroup label="Library" items={SIDEBAR_LIBRARY} />
          <NavGroup label="Manage" items={SIDEBAR_MANAGE} />
        </nav>

        <SidebarPlaylists />
      </div>
    </aside>
  );
}

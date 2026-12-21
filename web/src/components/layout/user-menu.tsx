"use client";

import Link from "next/link";
import { ArrowRightLeft, AudioWaveform, BarChart3, Blend, DatabaseBackup, Gift, History, Hourglass, Library, LibraryBig, LogOut, Radar, Settings, ShieldCheck, SlidersHorizontal, Sparkles, Tags, UserRound, Waves, Workflow, Wrench } from "lucide-react";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useAuth } from "@/lib/auth/auth-provider";
import { InstallMenuItem } from "./pwa";
import { hasPermission, roleLabel } from "@/lib/auth/permissions";
import type { Permission } from "@/lib/api/types";
import { canSeeFlow } from "@/lib/flow/flow-access";
import { useStatisticsPlace } from "@/lib/insights/use-place";
import { usePendingApprovals } from "@/components/flow/use-approvals";

/** Pages that left the sidebar: reachable here, and pinnable with + → Add library shortcut. */
const LIBRARY_PAGES: { href: string; label: string; icon: typeof Library; permission?: Permission }[] = [
  { href: "/library", label: "Browse the library", icon: Library, permission: "library.view" },
  { href: "/recent", label: "Listening history", icon: History },
  // Phase 43: Sonara Insights, or Statistics while it's off (the page destination "statistics")
  { href: "/insights", label: "Insights", icon: BarChart3, permission: "library.stream" },
  { href: "/rewind", label: "Rewind", icon: Gift, permission: "library.stream" },
  // Phase 41: Sonara Time Machine (pinnable as the page destination "time-machine")
  { href: "/time-machine", label: "Time Machine", icon: Hourglass, permission: "library.stream" },
  // Phase 42: Sonara Blend (pinnable as the page destination "blends")
  { href: "/blends", label: "Blends", icon: Blend, permission: "library.stream" },
  // Phase 44: Sonara Visualizer, while it's on for the server and for you (pinnable as the page destination "visualizer")
  { href: "/visualizer", label: "Visualizer", icon: Waves, permission: "library.stream" },
  { href: "/genres", label: "Genres", icon: Tags, permission: "library.view" },
  { href: "/smart-playlists", label: "Smart playlists", icon: Sparkles, permission: "playlists.create" },
  // Phase 35: Sonara Collections (pinnable as the page destination "collections")
  { href: "/collections", label: "Collections", icon: LibraryBig, permission: "collections.use" },
  // Phase 36: Sonara Quality (pinnable as the page destination "quality")
  { href: "/quality", label: "Quality", icon: AudioWaveform, permission: "quality.use" },
  // Phase 37: Sonara Watch (pinnable as the page destination "watch")
  { href: "/watch", label: "Watch", icon: Radar, permission: "library.stream" },
  // Phase 38: Sonara Migration (pinnable as the page destination "migration")
  { href: "/migration", label: "Migration center", icon: ArrowRightLeft, permission: "migration.use" },
  // Phase 40: Sonara Vault (pinnable as the page destination "vault")
  { href: "/vault", label: "Vault", icon: DatabaseBackup, permission: "vault.use" },
];

const MANAGEMENT: Permission[] = ["imports.create", "acquisition.request", "library.manage", "metadata.edit"];
const ADMIN: Permission[] = ["users.manage", "system.view", "system.manage", "audit.view"];

export function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

/** Phase 29: Flow, next to Music management, with how many approvals wait for you (read while the menu is open). */
function FlowMenuItem() {
  const { count } = usePendingApprovals();
  return (
    <DropdownMenuItem asChild>
      <Link href="/flow" data-testid="user-menu-flow">
        <Workflow aria-hidden /> Flow
        {count > 0 && (
          <span className="ml-auto rounded-full bg-brand px-1.5 py-px text-[0.7rem] font-semibold tabular-nums text-brand-foreground">
            {count.toLocaleString("en-US")}
            <span className="sr-only"> {count === 1 ? "approval waits" : "approvals wait"} for you</span>
          </span>
        )}
      </Link>
    </DropdownMenuItem>
  );
}

export function UserMenu() {
  const { user, features, signOut } = useAuth();
  const statistics = useStatisticsPlace();
  if (!user) return null;
  const pages = LIBRARY_PAGES.filter((p) => p.href !== "/visualizer" || features?.visualizer).map((p) => (p.href === "/insights" ? { ...p, ...statistics } : p));
  const name = user.display_name || user.username;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        className="rounded-full outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
        // The visible initials start the name (WCAG 2.5.3, label in name).
        aria-label={`${initials(name)}, account menu for ${name}`}
        data-testid="user-menu-trigger"
      >
        <Avatar>
          <AvatarFallback className="bg-secondary text-xs font-semibold text-secondary-foreground">
            {initials(name)}
          </AvatarFallback>
        </Avatar>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-60">
        <DropdownMenuLabel className="grid gap-0.5 py-2">
          <span className="truncate text-sm font-medium text-foreground">{name}</span>
          <span className="truncate text-xs font-normal text-muted-foreground">
            @{user.username} · {user.roles.map(roleLabel).join(", ") || "No role"}
          </span>
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuGroup>
          <DropdownMenuItem asChild>
            <Link href="/settings/profile">
              <UserRound aria-hidden /> Profile
            </Link>
          </DropdownMenuItem>
          <DropdownMenuItem asChild>
            <Link href="/settings">
              <Settings aria-hidden /> Settings
            </Link>
          </DropdownMenuItem>
          <DropdownMenuItem asChild>
            <Link href="/settings/workspace">
              <SlidersHorizontal aria-hidden /> Sidebar and layout
            </Link>
          </DropdownMenuItem>
          {MANAGEMENT.some((p) => hasPermission(user, p)) && (
            <DropdownMenuItem asChild>
              <Link href="/manage">
                <Wrench aria-hidden /> Music management
              </Link>
            </DropdownMenuItem>
          )}
          {canSeeFlow(user) && <FlowMenuItem />}
          {ADMIN.some((p) => hasPermission(user, p)) && (
            <DropdownMenuItem asChild>
              <Link href="/administration">
                <ShieldCheck aria-hidden /> Administration
              </Link>
            </DropdownMenuItem>
          )}
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuGroup>
          <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">Library pages</DropdownMenuLabel>
          {pages.filter((p) => !p.permission || hasPermission(user, p.permission)).map((p) => (
            <DropdownMenuItem key={p.href} asChild>
              <Link href={p.href}>
                <p.icon aria-hidden /> {p.label}
              </Link>
            </DropdownMenuItem>
          ))}
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <InstallMenuItem />
        <DropdownMenuItem onSelect={() => void signOut()}>
          <LogOut aria-hidden /> Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

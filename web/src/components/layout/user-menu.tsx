"use client";

import Link from "next/link";
import { BarChart3, Gift, History, Library, LogOut, Settings, ShieldCheck, SlidersHorizontal, Sparkles, Tags, UserRound, Wrench } from "lucide-react";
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

/** Pages that left the sidebar: reachable here, and pinnable with + → Add library shortcut. */
const LIBRARY_PAGES: { href: string; label: string; icon: typeof Library; permission?: Permission }[] = [
  { href: "/library", label: "Browse the library", icon: Library, permission: "library.view" },
  { href: "/recent", label: "Listening history", icon: History },
  { href: "/stats", label: "Statistics", icon: BarChart3, permission: "library.stream" },
  { href: "/rewind", label: "Rewind", icon: Gift, permission: "library.stream" },
  { href: "/genres", label: "Genres", icon: Tags, permission: "library.view" },
  { href: "/smart-playlists", label: "Smart playlists", icon: Sparkles, permission: "playlists.create" },
];

const MANAGEMENT: Permission[] = ["imports.create", "acquisition.request", "library.manage", "metadata.edit"];
const ADMIN: Permission[] = ["users.manage", "system.view", "system.manage", "audit.view"];

export function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

export function UserMenu() {
  const { user, signOut } = useAuth();
  if (!user) return null;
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
          {LIBRARY_PAGES.filter((p) => !p.permission || hasPermission(user, p.permission)).map((p) => (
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

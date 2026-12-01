"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";
import { RequirePermission } from "../settings-nav";

/** The storage pages. Rules, migrations, replication and integrity have their own pages under the same address. */
export const STORAGE_SECTIONS = [
  { href: "/settings/storage", label: "Overview" },
  { href: "/settings/storage/providers", label: "Providers" },
  { href: "/settings/storage/cache", label: "Cache" },
  { href: "/settings/storage/streaming", label: "Streaming" },
  { href: "/settings/storage/usage", label: "Cloud Usage" },
  { href: "/settings/storage/rules", label: "Rules" },
  { href: "/settings/storage/migrations", label: "Migrations" },
  { href: "/settings/storage/replications", label: "Replication" },
  { href: "/settings/storage/integrity", label: "Integrity" },
  { href: "/settings/storage/allowances", label: "Allowances" },
  { href: "/settings/storage/protection", label: "Usage protection" },
  { href: "/settings/storage/transfers", label: "Background transfers" },
] as const;

/** Which storage section a path belongs to: a location's pages and the wizard are part of the overview. */
export function activeStorageSection(pathname: string): string {
  const path = pathname.replace(/\/+$/, "");
  const match = STORAGE_SECTIONS.slice(1).find((s) => path === s.href || path.startsWith(`${s.href}/`));
  return match?.href ?? "/settings/storage";
}

function StorageNav() {
  const pathname = usePathname();
  const active = activeStorageSection(pathname);
  return (
    <nav aria-label="Storage" className="-mx-1 min-w-0 overflow-x-auto" data-testid="storage-nav">
      <ul className="flex gap-1 px-1 pb-1 md:flex-wrap">
        {STORAGE_SECTIONS.map((s) => {
          const on = s.href === active;
          return (
            <li key={s.href}>
              <Link
                href={s.href}
                aria-current={on ? "page" : undefined}
                className={cn(
                  "flex h-9 items-center rounded-lg px-3 text-sm font-medium whitespace-nowrap outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
                  on ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
                )}
              >
                {s.label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

/** Every storage page: the permission check (the server enforces it too) and the storage sub-navigation. */
export function StorageShell({ children }: { children: ReactNode }) {
  return (
    <RequirePermission permission="storage.manage">
      <div className="grid min-w-0 gap-5">
        <StorageNav />
        <div className="min-w-0">{children}</div>
      </div>
    </RequirePermission>
  );
}

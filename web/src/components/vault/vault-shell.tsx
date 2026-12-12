"use client";

/**
 * Sonara Vault (Phase 40), W1: the frame of the Vault center's pages: title, grouped section links (a vertical list on
 * larger screens, scrolling chips on phones) and the center's permission check (`vault.use`; demo guests are refused
 * by the server, so they get the demo notice). Sections come from `lib/vault/nav.ts` and appear only once their page
 * works and the person may open it; each page checks its own permission too.
 */
import { KeyRound } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { PageHeader } from "@/components/layout/page-header";
import { EmptyState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { activeVaultSection, canUseVault, groupedVaultSections, visibleVaultSections, type VaultSection } from "@/lib/vault/nav";
import { cn } from "@/lib/utils";

function SectionLink({ section, active }: { section: VaultSection; active: boolean }) {
  return (
    <Link
      href={section.href}
      aria-current={active ? "page" : undefined}
      className={cn(
        "flex h-9 shrink-0 items-center rounded-lg px-3 text-sm font-medium whitespace-nowrap outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
        active ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
      )}
    >
      {section.label}
    </Link>
  );
}

export function VaultNav() {
  const pathname = usePathname();
  const user = useCurrentUser();
  const sections = visibleVaultSections(user);
  const active = activeVaultSection(pathname, sections);
  if (sections.length === 0) return null;
  const groups = groupedVaultSections(sections);
  return (
    <nav aria-label="Vault" className="min-w-0">
      {/* Phones: horizontally scrolling chips */}
      <ul className="scrollbar-thin -mx-4 flex gap-1 overflow-x-auto px-4 pb-2 md:hidden">
        {sections.map((s) => (
          <li key={s.href}>
            <SectionLink section={s} active={s.href === active} />
          </li>
        ))}
      </ul>
      {/* Larger screens: grouped vertical list */}
      <div className="hidden gap-5 md:grid">
        {groups.map((g) => (
          <div key={g.group} className="grid gap-1">
            <p className="px-3 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground">{g.label}</p>
            <ul className="grid gap-0.5">
              {g.sections.map((s) => (
                <li key={s.href}>
                  <SectionLink section={s} active={s.href === active} />
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </nav>
  );
}

/** Shown instead of the Vault center to people without `vault.use`. */
export function VaultAccessNeeded() {
  return (
    <EmptyState
      icon={KeyRound}
      title="Vault isn’t available for your account"
      description="Vault needs the vault.use permission. Ask an administrator to add it to your role."
      className="mt-6"
    />
  );
}

export function VaultShell({ children }: { children: ReactNode }) {
  const user = useCurrentUser();
  const demo = useDemoRestriction("vault");
  if (demo) return <EmptyState icon={KeyRound} title="Vault isn’t available in the demo" description="Backups and recovery can’t be used with a demo account." className="mt-6" />;
  if (!canUseVault(user)) return <VaultAccessNeeded />;
  return (
    <div className="grid min-w-0 gap-4 pt-4 md:pt-6" data-testid="vault-shell">
      <PageHeader
        title="Vault"
        description="Backups, recovery points and recovery for this server: what is protected, where the copies are, and how to get things back."
        className="pb-0"
      />
      <div className="grid min-w-0 grid-cols-1 gap-6 md:grid-cols-[13rem_minmax(0,1fr)] md:gap-10">
        <VaultNav />
        <div className="grid min-w-0 content-start gap-6">{children}</div>
      </div>
    </div>
  );
}

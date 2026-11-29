"use client";

import { KeyRound } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { PageHeader } from "@/components/layout/page-header";
import { EmptyState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canSeeFlow } from "@/lib/flow/flow-access";
import { cn } from "@/lib/utils";
import { FlowStatusBanner } from "./flow-status";
import { usePendingApprovals } from "./use-approvals";

const SECTIONS = [
  { href: "/flow", label: "Workflows" },
  { href: "/flow/runs", label: "Runs" },
  { href: "/flow/approvals", label: "Approvals" },
  { href: "/flow/templates", label: "Templates" },
] as const;

/** Which Flow section a path belongs to: /flow/<id>/runs is part of Runs, the rest of /flow/<id> of Workflows. */
export function activeFlowSection(pathname: string): string {
  if (pathname.startsWith("/flow/approvals")) return "/flow/approvals";
  if (pathname.startsWith("/flow/templates")) return "/flow/templates";
  if (pathname.startsWith("/flow/runs") || /^\/flow\/[^/]+\/runs/.test(pathname)) return "/flow/runs";
  return "/flow";
}

function FlowNav() {
  const pathname = usePathname();
  const active = activeFlowSection(pathname);
  const { count } = usePendingApprovals({ poll: true });
  return (
    <nav aria-label="Flow" className="-mx-1 overflow-x-auto">
      <ul className="flex gap-1 px-1">
        {SECTIONS.map((s) => {
          const on = s.href === active;
          return (
            <li key={s.href}>
              <Link
                href={s.href}
                aria-current={on ? "page" : undefined}
                className={cn(
                  "flex h-9 items-center gap-2 rounded-lg px-3 text-sm font-medium whitespace-nowrap outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
                  on ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
                )}
              >
                {s.label}
                {s.href === "/flow/approvals" && count > 0 && (
                  <span className="rounded-full bg-brand px-1.5 py-px text-[0.7rem] font-semibold tabular-nums text-brand-foreground" data-testid="approvals-count">
                    <span className="sr-only">, </span>
                    {count.toLocaleString("en-US")}
                    <span className="sr-only"> waiting for you</span>
                  </span>
                )}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

/** Shown instead of a Flow page to people without `flow.use` or `flow.manage`. */
export function FlowAccessNeeded() {
  return (
    <EmptyState
      icon={KeyRound}
      title="Flow isn’t available for your account"
      description="Workflows need the “Use Flow” permission (flow.use). Ask an administrator to add it to your role if you’d like to automate things."
      className="mt-6"
    />
  );
}

/** The frame of the Flow pages: title, section links, the server-wide banner, and the permission check. */
export function FlowShell({ title, description, actions, children, testId }: { title: ReactNode; description?: ReactNode; actions?: ReactNode; children: ReactNode; testId?: string }) {
  const user = useCurrentUser();
  if (!canSeeFlow(user)) return <FlowAccessNeeded />;
  return (
    <div className="grid min-w-0 gap-4 pt-4" data-testid={testId}>
      <PageHeader title={title} description={description} actions={actions} className="pb-0" />
      <FlowNav />
      <FlowStatusBanner />
      {children}
    </div>
  );
}

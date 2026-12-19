"use client";

/**
 * Sonara Insights (Phase 43): what the library's pages share: the three tabs, when the library was counted and "Check again",
 * and what is shown while there is no count yet. Quality uses the counting parts, too.
 */
import type { UseQueryResult } from "@tanstack/react-query";
import { Hourglass, Music, RotateCw } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useGuestDemo } from "@/lib/auth/use-demo";
import { keepPeriod } from "@/lib/insights/period";
import { LIBRARY_TABS, type LibraryTab } from "@/lib/insights/w3/details";
import { useCheckAgain } from "@/lib/insights/w3/hooks";
import type { Counted } from "@/lib/insights/w3/types";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import { PageBody } from "../w3/parts";

/** Counts the library again, for people who manage it. Everybody's numbers come from the same count. */
export function CheckAgain({ counting }: { counting: boolean }) {
  const user = useCurrentUser();
  const guest = useGuestDemo() !== null;
  const check = useCheckAgain();
  if (!hasPermission(user, "library.manage") || guest) return null;
  return (
    <Button
      variant="outline"
      size="sm"
      disabled={counting || check.isPending}
      onClick={() => check.mutate(undefined, { onSuccess: () => toast.success("Counting the library", { description: "The numbers here change when it’s done." }), onError: (error) => toast.error(errorMessage(error, "Couldn’t start the count.")) })}
      data-testid="library-check-again"
    >
      <RotateCw aria-hidden /> Check again
    </Button>
  );
}

/** "Counted Dec 18, 2026, 5:07 PM", or how far the count is. */
export function CountedLine({ counted }: { counted: Counted }) {
  const { computed_at, counting, percent, live } = counted;
  if (!computed_at && !counting) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted-foreground" data-testid="library-counted">
      {computed_at && (
        <span>
          Counted <time dateTime={computed_at}>{formatDateTime(computed_at)}</time>
          {live && ", over what your account may see"}
        </span>
      )}
      <span role="status">{counting && `Being counted now${percent !== null ? `: ${Math.round(percent)}%` : ""}`}</span>
    </div>
  );
}

/** Draws numbers of the daily count, or says that there are none yet. */
export function CountedBody<T extends Counted>({ query, title, children }: { query: UseQueryResult<T, unknown>; title: string; children: (data: T) => ReactNode }) {
  return (
    <PageBody query={query} title={title}>
      {(data) => (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CountedLine counted={data} />
            <CheckAgain counting={data.counting || data.state === "counting"} />
          </div>
          {data.state === "ready" ? (
            children(data)
          ) : (
            <EmptyState icon={Hourglass} title={data.state === "counting" ? "The library is being counted" : "This takes too long to count"} description={data.message ?? "The numbers are here in a few minutes."} />
          )}
        </>
      )}
    </PageBody>
  );
}

/** There is no music yet; people who manage the library are shown where it comes from. */
export function NoMusic({ description }: { description: string }) {
  const manages = hasPermission(useCurrentUser(), "library.manage");
  return (
    <EmptyState
      icon={Music}
      title="There is no music here yet"
      description={description}
      action={
        manages ? (
          <Button asChild variant="outline">
            <Link href="/settings/library">Open the library settings</Link>
          </Button>
        ) : undefined
      }
    />
  );
}

export function LibraryFrame({ tab, children }: { tab: LibraryTab; children: ReactNode }) {
  const search = keepPeriod(useSearchParams());
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid={`insights-library-${tab}`}>
      <div className="grid min-w-0 gap-3">
        <PageIntro title="Library" description="What there is, what is missing, and what you play of it." />
        <nav aria-label="Library" className="scrollbar-thin -mx-1 overflow-x-auto">
          <ul className="flex gap-1 px-1 pb-1">
            {(Object.keys(LIBRARY_TABS) as LibraryTab[]).map((key) => (
              <li key={key}>
                <Link
                  href={`${LIBRARY_TABS[key].href}${search}`}
                  aria-current={key === tab ? "page" : undefined}
                  className={cn(
                    "flex h-8 items-center rounded-lg px-3 text-sm font-medium whitespace-nowrap outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
                    key === tab ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
                  )}
                >
                  {LIBRARY_TABS[key].label}
                </Link>
              </li>
            ))}
          </ul>
        </nav>
      </div>
      {children}
    </div>
  );
}

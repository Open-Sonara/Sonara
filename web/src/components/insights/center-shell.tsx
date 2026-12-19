"use client";

/**
 * Sonara Insights (Phase 43): the frame of the center's pages: title, the list of pages (a vertical list on larger screens,
 * scrolling chips on phones), "How this is calculated", and what is shown while Insights is off or somebody may not use it.
 * The pages come from `lib/insights/nav.ts` and are listed only once they work and the person may open them. A page is drawn
 * once it's known where the person stands (`GET /insights/status`), so it never starts with the wrong period or zone.
 */
import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { type ReactNode, useEffect, useRef } from "react";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import type { Workspace } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { useGuestDemo } from "@/lib/auth/use-demo";
import { insightsOff } from "@/lib/insights/api";
import { activeInsightsPage, canOpenPage, canUseInsights, INSIGHTS_HOME, INSIGHTS_SETTINGS, insightsPageBuilt, type InsightsPage, visibleInsightsPages } from "@/lib/insights/nav";
import { keepPeriod, parsePeriod, statsHref } from "@/lib/insights/period";
import type { InsightsStatus } from "@/lib/insights/types";
import { useInsightsStatus, useSaveInsightsPreferences } from "@/lib/insights/use-insights";
import { browserTimeZone } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";
import { WORKSPACE_KEY } from "@/lib/workspace/use-workspace";
import { MethodologyProvider, useExplain } from "./methodology";
import { AnswersFromWhen, NeedsConnection, useKeptAnswers } from "./offline/answers-from";
import { InsightsAccessNeeded, InsightsOff, PageAccessNeeded, RecordingOff } from "./parts";

function PageLink({ page, search, active }: { page: InsightsPage; search: string; active: boolean }) {
  return (
    <Link
      href={`${page.href}${search}`}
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

/** The list of pages. Links keep the period and the comparison; a filter belongs to one page's data and stays there. */
export function InsightsNav() {
  const pathname = usePathname();
  const search = keepPeriod(useSearchParams());
  const user = useCurrentUser();
  const { yours, server } = visibleInsightsPages(user);
  const active = activeInsightsPage(pathname)?.key;
  const all = [...yours, ...server];
  const chips = useRef<HTMLUListElement>(null);
  // On a phone the chips scroll; the page somebody is on is always among the ones they see.
  useEffect(() => {
    const list = chips.current;
    const on = list?.querySelector<HTMLElement>("[aria-current=page]");
    if (!list || !on) return;
    const [row, chip] = [list.getBoundingClientRect(), on.getBoundingClientRect()];
    list.scrollLeft += chip.left - row.left - (row.width - chip.width) / 2;
  }, [active]);
  if (all.length < 2) return null;
  const links = (pages: InsightsPage[]) =>
    pages.map((p) => (
      <li key={p.key}>
        <PageLink page={p} search={p.key === "settings" ? "" : search} active={p.key === active} />
      </li>
    ));
  return (
    <nav aria-label="Insights" className="min-w-0">
      <ul ref={chips} className="scrollbar-thin -mx-4 flex gap-1 overflow-x-auto px-4 pb-2 md:hidden">{links(all)}</ul>
      <div className="hidden gap-5 md:grid">
        <ul className="grid gap-0.5">{links(yours)}</ul>
        {server.length > 0 && (
          <div className="grid gap-1">
            <p id="insights-nav-server" className="px-3 text-[0.7rem] font-semibold tracking-[0.08em] text-muted-foreground uppercase">
              Server
            </p>
            <ul aria-labelledby="insights-nav-server" className="grid gap-0.5">
              {links(server)}
            </ul>
          </div>
        )}
      </div>
    </nav>
  );
}

/**
 * Days are days in a time zone. While nobody chose one, the browser's is saved as the person's, once: until then the server
 * counts in UTC. A zone that was chosen is never replaced.
 */
export function useFirstTimeZone(status: InsightsStatus | undefined, skip: boolean) {
  const save = useSaveInsightsPreferences();
  const done = useRef(false);
  const { mutate } = save;
  const missing = status !== undefined && !status.timezone_chosen;
  useEffect(() => {
    if (!missing || skip || done.current) return;
    done.current = true;
    mutate({ timezone: browserTimeZone() });
  }, [missing, skip, mutate]);
}

function ExplainLink() {
  const explain = useExplain();
  if (!useInsightsStatus().isSuccess) return null; // while Insights is off there is nothing to explain
  return (
    <Button variant="outline" onClick={() => explain()} data-testid="insights-how">
      How this is calculated
    </Button>
  );
}

/** Cards, shares and the public profile aren't in the list of pages: they're about what the pages show. */
function SharingLink() {
  const pathname = usePathname();
  const ready = useInsightsStatus().isSuccess;
  if (!ready || !insightsPageBuilt("shared") || pathname.startsWith("/insights/shared")) return null;
  return (
    <Button asChild variant="outline" data-testid="insights-to-shared">
      <Link href="/insights/shared">Cards and sharing</Link>
    </Button>
  );
}

/** Statistics has the overview's place while Insights is off. */
function ToStatistics() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const target = statsHref(parsePeriod(useSearchParams()));
  useEffect(() => {
    // The menu may not know yet that Insights was turned off, and `/stats` asks it whether to come back here.
    queryClient.setQueryData<Workspace>(WORKSPACE_KEY, (w) => w && { ...w, insights: false });
    router.replace(target);
  }, [queryClient, router, target]);
  return (
    <LoadingRegion label="Opening Statistics">
      <ListSkeleton rows={4} />
    </LoadingRegion>
  );
}

function Content({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const user = useCurrentUser();
  const page = activeInsightsPage(pathname);
  const guest = useGuestDemo() !== null;
  const kept = useKeptAnswers(guest ? null : user.id); // before the first question, so nothing is missed
  const status = useInsightsStatus(canUseInsights(user));
  useFirstTimeZone(status.data, guest);
  if (pathname.startsWith(INSIGHTS_SETTINGS)) return children; // it has the switch
  const off = insightsOff(status.error);
  if (off) return pathname === INSIGHTS_HOME ? <ToStatistics /> : <InsightsOff by={off} />;
  if (status.isPending && status.fetchStatus === "paused" && kept) return <NeedsConnection />;
  if (status.isPending)
    return (
      <LoadingRegion label="Loading Insights">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  // With an answer from before, its page says from when it is.
  if (status.isError && !status.data) return <ErrorState error={status.error} title="Couldn’t load Insights" onRetry={() => void status.refetch()} />;
  if (page?.permissions && !canOpenPage(user, page.key)) return <PageAccessNeeded permission={page.permissions[0]} />;
  return (
    <>
      {!status.data.recording && status.data.history.first_day !== null && page?.group !== "server" && <RecordingOff />}
      <AnswersFromWhen />
      {children}
    </>
  );
}

/** What the numbers of a page are about: not every page is about one's own listening. */
function aboutPage(page: InsightsPage | null): string {
  if (page?.group === "server") return "What this server stores, sends and does, counted by Sonara itself.";
  if (page?.key === "library" || page?.key === "quality") return "What is in the library, and what you do with it.";
  return "What you listen to and when, counted from your own history.";
}

export function InsightsCenterShell({ children }: { children: ReactNode }) {
  const user = useCurrentUser();
  const page = activeInsightsPage(usePathname());
  if (!canUseInsights(user)) return <InsightsAccessNeeded />;
  return (
    <MethodologyProvider>
      <div className="grid min-w-0 gap-4 pt-4 md:pt-6" data-testid="insights-shell">
        <PageHeader
          title="Insights"
          description={aboutPage(page)}
          className="pb-0"
          actions={
            <>
              <SharingLink />
              <ExplainLink />
            </>
          }
        />
        <div className="grid min-w-0 grid-cols-1 gap-6 md:grid-cols-[11rem_minmax(0,1fr)] md:gap-10">
          <InsightsNav />
          <div className="grid min-w-0 content-start gap-6">
            <Content>{children}</Content>
          </div>
        </div>
      </div>
    </MethodologyProvider>
  );
}

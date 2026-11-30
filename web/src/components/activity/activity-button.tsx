"use client";

import { useQuery } from "@tanstack/react-query";
import { Activity, Archive, ChevronRight, Disc3, Download, FolderInput, FolderSearch, HardDrive, Import, Rss, Workflow, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import {
  ACTIVITY_TITLES,
  activityBadge,
  activityCurrent,
  activityHref,
  activityLabel,
  activityPercent,
  activityPollInterval,
  activityStatus,
  canSeeActivity,
  visibleSections,
} from "@/lib/activity/activity";
import { meApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { ActivityKey, ActivitySection } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { cn } from "@/lib/utils";

const ICONS: Record<ActivityKey, LucideIcon> = {
  downloads: Download,
  scans: FolderSearch,
  imports: Import,
  subscriptions: Rss,
  inbox: FolderInput,
  compilations: Disc3,
  automations: Workflow,
  backups: Archive,
  storage: HardDrive,
};

/**
 * What runs in the background. Polls every few seconds while something runs and every half minute otherwise (only
 * while the tab is visible); finished downloads, scans and imports also refresh it through their notifications.
 */
export function useActivity() {
  const { user } = useAuth();
  return useQuery({
    queryKey: queryKeys.activity,
    queryFn: meApi.activity,
    enabled: canSeeActivity(user),
    staleTime: 2_000,
    refetchOnWindowFocus: true,
    refetchInterval: (q) => activityPollInterval(q.state.data),
    retry: false,
  });
}

function ActivityRow({ section, href, onNavigate }: { section: ActivitySection; href: string | null; onNavigate: () => void }) {
  const Icon = ICONS[section.key];
  const title = ACTIVITY_TITLES[section.key];
  const current = activityCurrent(section);
  const percent = activityPercent(section);
  const body = (
    <>
      <span
        className={cn(
          "mt-0.5 grid size-8 shrink-0 place-items-center rounded-full bg-muted text-muted-foreground",
          section.running > 0 && "bg-brand/15 text-brand-text",
        )}
        aria-hidden
      >
        <Icon className="size-4" />
      </span>
      <span className="grid min-w-0 flex-1 gap-0.5">
        <span className="flex min-w-0 items-center gap-2 text-sm font-medium">
          <span className="truncate">{title}</span>
          {section.attention > 0 && (
            <span className="rounded-full bg-brand px-1.5 py-px text-[0.7rem] font-semibold tabular-nums text-brand-foreground" aria-hidden>
              {section.attention.toLocaleString("en-US")}
            </span>
          )}
        </span>
        <span className="text-xs text-pretty break-words text-muted-foreground" data-testid="activity-status">
          {activityStatus(section)}
        </span>
        {current && <span className="truncate text-xs text-foreground/80" title={current}>{current}</span>}
        {percent !== null && <Progress value={percent} className="mt-1 bg-foreground/10" aria-label={`${title}: ${percent}%`} />}
      </span>
    </>
  );
  const row = "flex min-w-0 items-start gap-3 rounded-lg px-2 py-2.5 text-left outline-none";
  return (
    <li>
      {href ? (
        <Link href={href} onClick={onNavigate} className={cn(row, "transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring")} data-testid={`activity-${section.key}`}>
          {body}
          <ChevronRight className="mt-2 size-4 shrink-0 text-muted-foreground" aria-hidden />
        </Link>
      ) : (
        <div className={row} data-testid={`activity-${section.key}`}>
          {body}
        </div>
      )}
    </li>
  );
}

/** The top bar's activity button: downloads, scans, imports, syncs, automations and backups at a glance. */
export function ActivityButton() {
  const { user } = useAuth();
  const activity = useActivity();
  const [open, setOpen] = useState(false);
  if (!canSeeActivity(user)) return null;
  const summary = activity.data;
  const active = summary?.active ?? 0;
  const attention = summary?.attention ?? 0;
  const sections = summary ? visibleSections(summary) : [];
  const close = () => setOpen(false);
  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) void activity.refetch();
      }}
    >
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={activityLabel(active, attention)}
          title="Activity"
          data-testid="activity-button"
          data-active={active}
          className="relative grid size-9 place-items-center rounded-full text-muted-foreground outline-none transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring data-[state=open]:bg-accent"
        >
          <Activity className={cn("size-5", active > 0 && "text-foreground")} aria-hidden />
          {active > 0 ? (
            <span
              className="absolute -right-0.5 -top-0.5 grid h-4 min-w-4 place-items-center rounded-full bg-foreground px-1 text-[0.6rem] font-semibold tabular-nums text-background"
              aria-hidden
              data-testid="activity-badge"
            >
              {activityBadge(active)}
            </span>
          ) : (
            attention > 0 && <span className="absolute top-1 right-1 size-2.5 rounded-full bg-brand ring-2 ring-sidebar" aria-hidden data-testid="activity-attention" />
          )}
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" collisionPadding={16} className="grid w-[min(22rem,calc(100vw-2rem))] gap-2 p-3" data-testid="activity-panel">
        <p className="text-sm font-semibold">Activity</p>
        {activity.isPending ? (
          <div className="grid gap-2" aria-hidden>
            <Skeleton className="h-12" />
            <Skeleton className="h-12" />
          </div>
        ) : activity.isError ? (
          <ErrorState error={activity.error} title="Couldn’t load activity" onRetry={() => void activity.refetch()} />
        ) : sections.length === 0 ? (
          <div className="grid justify-items-center gap-2 px-4 py-8 text-center">
            <Activity className="size-6 text-muted-foreground" aria-hidden />
            <p className="text-sm font-medium">Nothing running right now</p>
            <p className="text-xs text-muted-foreground">Imports, syncs and automations show up here while they run.</p>
          </div>
        ) : (
          <ul className="scrollbar-thin grid max-h-[min(28rem,60dvh)] gap-0.5 overflow-y-auto" aria-label="Background activity" data-testid="activity-list">
            {sections.map((s) => (
              <ActivityRow key={s.key} section={s} href={activityHref(s, user)} onNavigate={close} />
            ))}
          </ul>
        )}
      </PopoverContent>
    </Popover>
  );
}

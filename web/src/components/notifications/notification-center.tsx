"use client";

import { Bell, BellOff, CheckCheck, Download, Ellipsis, Import, Library, ListMusic, Mail, MailOpen, Rss, Server, Settings, ShieldAlert, Trash2, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import type { AppNotification } from "@/lib/api/types";
import { countLabel, notificationTarget } from "@/lib/notifications/notifications";
import { cn } from "@/lib/utils";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { useNotificationActions, useNotificationList, useUnreadCount } from "./use-notifications";

const CATEGORY_ICONS: Record<string, LucideIcon> = {
  playlists: ListMusic,
  imports: Import,
  subscriptions: Rss,
  downloads: Download,
  library: Library,
  system: Server,
  account: ShieldAlert,
};

function NotificationItem({ n, onOpen }: { n: AppNotification; onOpen: (n: AppNotification) => void }) {
  const { mark, remove } = useNotificationActions();
  const Icon = CATEGORY_ICONS[n.category] ?? Bell;
  const count = countLabel(n);
  const target = notificationTarget(n);
  return (
    <li className={cn("group relative flex min-w-0 items-start gap-3 rounded-lg px-2 py-2.5", !n.read && "bg-brand/5")} data-testid="notification" data-read={n.read || undefined}>
      <span className="mt-0.5 grid size-8 shrink-0 place-items-center rounded-full bg-muted text-muted-foreground" aria-hidden>
        <Icon className="size-4" />
      </span>
      <button
        type="button"
        onClick={() => onOpen(n)}
        className="grid min-w-0 flex-1 gap-0.5 rounded-md text-left outline-none focus-visible:ring-2 focus-visible:ring-ring"
        aria-label={`${n.read ? "" : "Unread: "}${n.title}${target ? "" : " (mark as read)"}`}
      >
        <span className={cn("text-sm text-pretty break-words", !n.read && "font-semibold")}>{n.title}</span>
        {n.body && <span className="text-xs text-muted-foreground text-pretty break-words">{n.body}</span>}
        <span className="text-xs text-muted-foreground">
          <time dateTime={n.updated_at} title={formatDateTime(n.updated_at)}>
            {formatRelativeTime(n.updated_at)}
          </time>
          {count && ` · ${count}`}
        </span>
      </button>
      {!n.read && <span className="mt-2 size-2 shrink-0 rounded-full bg-brand" aria-hidden />}
      <DropdownMenu>
        <DropdownMenuTrigger
          aria-label={`Actions for “${n.title}”`}
          className="grid size-8 shrink-0 place-items-center rounded-full text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring data-[state=open]:bg-accent"
        >
          <Ellipsis className="size-4" aria-hidden />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-44">
          {n.read ? (
            <DropdownMenuItem onSelect={() => void mark([n.id], false)}>
              <Mail aria-hidden /> Mark as unread
            </DropdownMenuItem>
          ) : (
            <DropdownMenuItem onSelect={() => void mark([n.id], true)}>
              <MailOpen aria-hidden /> Mark as read
            </DropdownMenuItem>
          )}
          <DropdownMenuItem variant="destructive" onSelect={() => void remove(n.id)}>
            <Trash2 aria-hidden /> Delete
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </li>
  );
}

/** Notifications with All/Unread, infinite scroll and the bulk actions. Used in the bell panel and on /notifications. */
export function NotificationList({ compact = false, onNavigate }: { compact?: boolean; onNavigate?: () => void }) {
  const router = useRouter();
  const [unreadOnly, setUnreadOnly] = useState(false);
  const list = useNotificationList(unreadOnly);
  const unread = useUnreadCount().data ?? 0;
  const { mark, clearRead } = useNotificationActions();
  const sentinel = useRef<HTMLLIElement>(null);
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = list;

  useEffect(() => {
    const el = sentinel.current;
    if (!el || !hasNextPage) return;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting) && !isFetchingNextPage) void fetchNextPage();
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);

  const open = (n: AppNotification) => {
    if (!n.read) void mark([n.id], true);
    const target = notificationTarget(n);
    if (target) {
      onNavigate?.();
      router.push(target);
    }
  };

  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <div className="grid min-w-0 gap-2">
      <div className="flex flex-wrap items-center gap-1">
        <div className="flex rounded-lg bg-muted p-0.5" role="group" aria-label="Show">
          {[
            { value: false, label: "All" },
            { value: true, label: "Unread" },
          ].map((o) => (
            <button
              key={o.label}
              type="button"
              aria-pressed={unreadOnly === o.value}
              onClick={() => setUnreadOnly(o.value)}
              className="rounded-md px-2.5 py-1 text-xs font-medium text-muted-foreground outline-none transition-colors aria-pressed:bg-background aria-pressed:text-foreground aria-pressed:shadow-sm focus-visible:ring-2 focus-visible:ring-ring"
            >
              {o.label}
            </button>
          ))}
        </div>
        <div className="ml-auto flex items-center gap-1">
          {unread > 0 && (
            <Button size="sm" variant="ghost" onClick={() => void mark("all", true)}>
              <CheckCheck aria-hidden /> Mark all read
            </Button>
          )}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button size="icon-sm" variant="ghost" aria-label="More notification actions">
                <Ellipsis aria-hidden />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-52">
              <DropdownMenuItem onSelect={() => void clearRead()}>
                <Trash2 aria-hidden /> Clear read
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem asChild>
                <Link href="/settings/notifications" onClick={onNavigate}>
                  <Settings aria-hidden /> Notification settings
                </Link>
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>
      <div className={cn("min-w-0", compact && "scrollbar-thin max-h-[min(28rem,60dvh)] overflow-y-auto")}>
        {list.isPending ? (
          <div className="grid gap-2 p-1" aria-hidden>
            {Array.from({ length: 3 }, (_, i) => (
              <Skeleton key={i} className="h-14" />
            ))}
          </div>
        ) : list.isError ? (
          <ErrorState error={list.error} title="Couldn’t load notifications" onRetry={() => void list.refetch()} />
        ) : items.length === 0 ? (
          <div className="grid justify-items-center gap-2 px-4 py-10 text-center">
            <BellOff className="size-6 text-muted-foreground" aria-hidden />
            <p className="text-sm font-medium">{unreadOnly ? "You’re all caught up" : "No notifications yet"}</p>
            <p className="text-xs text-muted-foreground">Shared playlists and changes to your playlists show up here.</p>
          </div>
        ) : (
          <ul className="grid gap-0.5" aria-label="Notifications" data-testid="notification-list">
            {items.map((n) => (
              <NotificationItem key={n.id} n={n} onOpen={open} />
            ))}
            {hasNextPage && (
              <li ref={sentinel} className="py-2 text-center text-xs text-muted-foreground">
                {isFetchingNextPage ? "Loading…" : (
                  <button type="button" className="underline" onClick={() => void fetchNextPage()}>
                    Load more
                  </button>
                )}
              </li>
            )}
          </ul>
        )}
      </div>
    </div>
  );
}

/** The bell in the top bar, with the unread count and the notification panel. */
export function NotificationBell() {
  const unread = useUnreadCount().data ?? 0;
  const [open, setOpen] = useState(false);
  const label = unread > 0 ? `Notifications, ${unread} unread` : "Notifications";
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={label}
          title="Notifications"
          data-testid="notification-bell"
          data-unread={unread}
          className="relative grid size-9 place-items-center rounded-full text-muted-foreground outline-none transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring data-[state=open]:bg-accent"
        >
          <Bell className="size-5" aria-hidden />
          {unread > 0 && (
            <span
              className="absolute -right-0.5 -top-0.5 grid h-4 min-w-4 place-items-center rounded-full bg-brand px-1 text-[0.6rem] font-semibold tabular-nums text-brand-foreground"
              aria-hidden
              data-testid="notification-badge"
            >
              {unread > 99 ? "99+" : unread}
            </span>
          )}
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="grid w-[min(24rem,calc(100vw-2rem))] gap-2 p-3" data-testid="notification-panel">
        <div className="flex items-center justify-between gap-2">
          <p className="text-sm font-semibold">Notifications</p>
          <Link href="/notifications" onClick={() => setOpen(false)} className="rounded-sm text-xs font-medium text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
            Open all
          </Link>
        </div>
        {open && <NotificationList compact onNavigate={() => setOpen(false)} />}
      </PopoverContent>
    </Popover>
  );
}

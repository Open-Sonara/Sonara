"use client";

/**
 * Sonara Watch (Phase 37), WD: one Discovery Inbox item: what it is, why it's here (the person's own reasons), what
 * can be done with it (each action calls the service behind it, which checks permissions again) and the decisions
 * that keep it out of the inbox (dismiss, snooze, ignore, done) or bring it back (restore).
 */
import { BellOff, Check, EyeOff, ListMusic, Play, RotateCcw, X } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import type { Playlist } from "@/lib/api/types";
import { INBOX_ACTION_LABELS, INBOX_KIND_LABELS, IN_APP_ACTIONS, isDecision, itemHref } from "@/lib/watch/discovery";
import type { InboxAction, InboxItem, InboxKind } from "@/lib/watch/types";
import { Reasons } from "./reasons";

const KIND_TONES: Partial<Record<InboxKind, Tone>> = {
  approval: "warning",
  acquisition_opportunity: "good",
  monitoring_issue: "bad",
  new_release: "good",
};

const STATE_LABELS = { dismissed: "Dismissed", snoozed: "Snoozed", ignored: "Ignored", done: "Done" } as const;

function when(value: string): string {
  return new Date(value).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
}

export interface InboxItemHandlers {
  /** An action the server carries out (decisions included); `params` as the action takes them. */
  onAction: (item: InboxItem, action: InboxAction, params?: Record<string, unknown>) => void;
  onSnooze: (item: InboxItem) => void;
  onPlay?: (item: InboxItem) => void;
}

export function InboxItemCard({
  item,
  selected,
  onSelect,
  busy,
  playlists,
  handlers,
  compact = false,
}: {
  item: InboxItem;
  selected?: boolean;
  /** Without it the item can't be selected (the artist page's short list). */
  onSelect?: (selected: boolean) => void;
  busy: boolean;
  /** Playlists the person may add to (for "Add to playlist"). */
  playlists?: Pick<Playlist, "id" | "name">[];
  handlers: InboxItemHandlers;
  /** The artist page's short list: Ignore and Done stay in the inbox. */
  compact?: boolean;
}) {
  const href = itemHref(item);
  const serverActions = item.actions.filter((a) => !IN_APP_ACTIONS.includes(a) && !isDecision(a) && a !== "add_to_playlist");
  const canAddToPlaylist = item.actions.includes("add_to_playlist") && playlists !== undefined;
  const decisions = item.actions.filter(isDecision);
  const titleId = `inbox-item-${item.item_key.replace(/[^a-zA-Z0-9_-]/g, "-")}`;
  return (
    <li className="flex min-w-0 gap-3 rounded-xl border bg-card p-3" data-testid="inbox-item" data-kind={item.kind} data-key={item.item_key}>
      {onSelect && (
        <div className="pt-1">
          <Checkbox checked={Boolean(selected)} onCheckedChange={(v) => onSelect(v === true)} aria-label={`Select “${item.title}”`} />
        </div>
      )}
      <div className="grid min-w-0 flex-1 gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <ToneBadge tone={KIND_TONES[item.kind] ?? "neutral"}>{INBOX_KIND_LABELS[item.kind] ?? item.kind}</ToneBadge>
          {item.state && (
            <ToneBadge tone="neutral">
              {item.state === "snoozed" && item.snooze_until ? `Snoozed until ${when(item.snooze_until)}` : STATE_LABELS[item.state]}
            </ToneBadge>
          )}
          <span className="text-xs text-muted-foreground">
            <time dateTime={item.observed_at}>{when(item.observed_at)}</time>
          </span>
        </div>
        <div className="grid min-w-0 gap-0.5">
          <p id={titleId} className="min-w-0 font-medium break-words">
            {href ? (
              <Link href={href} className="underline-offset-4 hover:underline">
                {item.title}
              </Link>
            ) : (
              item.title
            )}
          </p>
          {item.subtitle && <p className="min-w-0 text-sm break-words text-muted-foreground">{item.subtitle}</p>}
        </div>
        <Reasons reasons={item.reasons} />
        <div className="flex flex-wrap gap-1.5">
          {item.playable && item.track_id && handlers.onPlay && (
            <Button size="sm" variant="outline" disabled={busy} onClick={() => handlers.onPlay?.(item)}>
              <Play aria-hidden /> Play
            </Button>
          )}
          {serverActions.map((action) => (
            <Button key={action} size="sm" variant="outline" disabled={busy} onClick={() => handlers.onAction(item, action)}>
              {INBOX_ACTION_LABELS[action]}
            </Button>
          ))}
          {canAddToPlaylist && (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button size="sm" variant="outline" disabled={busy}>
                  <ListMusic aria-hidden /> Add to playlist
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start" className="max-h-80 w-60 overflow-y-auto">
                {playlists.length === 0 ? (
                  <DropdownMenuLabel className="font-normal text-muted-foreground">No playlists you can add to</DropdownMenuLabel>
                ) : (
                  playlists.map((p) => (
                    <DropdownMenuItem key={p.id} onSelect={() => handlers.onAction(item, "add_to_playlist", { playlist_id: p.id })}>
                      <span className="truncate">{p.name}</span>
                    </DropdownMenuItem>
                  ))
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          )}
          {decisions.includes("dismiss") && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => handlers.onAction(item, "dismiss")}>
              <X aria-hidden /> Dismiss
            </Button>
          )}
          {decisions.includes("snooze") && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => handlers.onSnooze(item)}>
              <BellOff aria-hidden /> Snooze…
            </Button>
          )}
          {!compact && decisions.includes("ignore") && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => handlers.onAction(item, "ignore")} title="Never show this item again">
              <EyeOff aria-hidden /> Ignore
            </Button>
          )}
          {!compact && decisions.includes("done") && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => handlers.onAction(item, "done")}>
              <Check aria-hidden /> Done
            </Button>
          )}
          {decisions.includes("restore") && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => handlers.onAction(item, "restore")}>
              <RotateCcw aria-hidden /> Restore
            </Button>
          )}
        </div>
      </div>
    </li>
  );
}

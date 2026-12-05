"use client";

/**
 * Sonara Watch (Phase 37), WN: private calendar feeds (§53.10): make one (a name and what it shows), copy its address
 * once (only a hash of the token is kept), revoke it. Feeds carry releases with a known day only, with no artwork and
 * no links.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarPlus, KeyRound } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { formatRelativeTime } from "@/lib/utils/format";
import { type CalendarFeedView, type CreatedFeed, feedAddress, feedFilterText, type FeedFilters, notifyApi, notifyKeys, webcalAddress } from "@/lib/watch/notify";

const TYPES = [
  { value: "album", label: "Albums" },
  { value: "ep", label: "EPs" },
  { value: "single", label: "Singles" },
];

function NewFeedForm({ onCreated }: { onCreated: (feed: CreatedFeed) => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("My releases");
  const [followedOnly, setFollowedOnly] = useState(false);
  const [monitoredOnly, setMonitoredOnly] = useState(false);
  const [types, setTypes] = useState<string[]>([]);
  const create = useMutation({
    mutationFn: () => notifyApi.createFeed(name.trim(), { followed_only: followedOnly, monitored_only: monitoredOnly, primary_types: types } satisfies Partial<FeedFilters>),
    onSuccess: (feed) => {
      void queryClient.invalidateQueries({ queryKey: notifyKeys.feeds });
      onCreated(feed);
    },
    onError: (e) => {
      if (isApiError(e) && e.code === "demo_restricted") toast.error("Calendar feeds aren’t available in the demo.");
      else toast.error(errorMessage(e, "Couldn’t make the feed."));
    },
  });
  const nameError = name.trim() === "" ? "Give the feed a name" : name.trim().length > 100 ? "At most 100 characters" : null;
  return (
    <form
      className="grid gap-3 rounded-2xl border p-4"
      data-testid="calendar-feed-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (!nameError) create.mutate();
      }}
    >
      <FormField label="Name" error={nameError}>
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} />}
      </FormField>
      <fieldset className="grid gap-2">
        <legend className="text-sm font-medium">What it shows</legend>
        <div className="flex items-center gap-2">
          <Checkbox id="feed-followed" checked={followedOnly} onCheckedChange={(c) => setFollowedOnly(c === true)} />
          <Label htmlFor="feed-followed">Only artists I follow</Label>
        </div>
        <div className="flex items-center gap-2">
          <Checkbox id="feed-monitored" checked={monitoredOnly} onCheckedChange={(c) => setMonitoredOnly(c === true)} />
          <Label htmlFor="feed-monitored">Only what I monitor</Label>
        </div>
        <div className="flex flex-wrap gap-4">
          {TYPES.map((t) => (
            <div key={t.value} className="flex items-center gap-2">
              <Checkbox
                id={`feed-type-${t.value}`}
                checked={types.includes(t.value)}
                onCheckedChange={(c) => setTypes((current) => (c === true ? [...current, t.value] : current.filter((v) => v !== t.value)))}
              />
              <Label htmlFor={`feed-type-${t.value}`}>{t.label}</Label>
            </div>
          ))}
        </div>
        <p className="text-xs text-muted-foreground">No type ticked: every type. Releases known only to the month or year aren’t in feeds (a calendar event needs a day).</p>
      </fieldset>
      <Button type="submit" className="justify-self-start" disabled={create.isPending || nameError !== null}>
        <CalendarPlus aria-hidden />
        {create.isPending ? "Making the feed…" : "Make a calendar feed"}
      </Button>
    </form>
  );
}

/** The address of a feed just made: shown this once. */
function NewFeedDialog({ feed, onClose }: { feed: CreatedFeed | null; onClose: () => void }) {
  const origin = typeof window === "undefined" ? "http://localhost" : window.location.origin;
  const address = feed ? feedAddress(feed.url, origin) : "";
  return (
    <Dialog open={feed !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-xl" data-testid="calendar-feed-created">
        <DialogHeader>
          <DialogTitle>Your calendar feed address</DialogTitle>
          <DialogDescription>
            Add it to your calendar app as a subscription (“From URL” or “Subscribe to calendar”). Copy it now: it won’t be shown again. Anyone with the address can see the
            releases in it; revoke the feed if it leaks.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-2 rounded-xl border bg-muted/40 p-3">
          <p className="flex items-center gap-1.5 text-sm font-medium">
            <KeyRound className="size-3.5 text-muted-foreground" aria-hidden />
            {feed?.name}
          </p>
          <div className="flex min-w-0 items-center gap-2">
            <code className="min-w-0 flex-1 font-mono text-xs break-all" data-testid="calendar-feed-url">
              {address}
            </code>
            <CopyButton value={address} label="Copy" />
          </div>
          {address.startsWith("http") && (
            <a href={webcalAddress(address)} className="justify-self-start text-sm underline underline-offset-4">
              Open in my calendar app
            </a>
          )}
        </div>
        <DialogFooter>
          <Button type="button" onClick={onClose}>
            I’ve copied it
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function FeedRow({ feed, onRevoke }: { feed: CalendarFeedView; onRevoke: (feed: CalendarFeedView) => void }) {
  const revoked = feed.revoked_at !== null;
  return (
    <li className="grid gap-2 px-4 py-3 sm:flex sm:flex-wrap sm:items-center sm:justify-between" data-testid="calendar-feed" data-revoked={revoked}>
      <div className="grid min-w-0 gap-0.5">
        <p className="truncate font-medium">{feed.name}</p>
        <p className="text-xs text-muted-foreground">
          <span className="font-mono">{feed.prefix}…</span> · {feedFilterText(feed.filters)}
        </p>
        <p className="text-xs text-muted-foreground">
          {revoked ? `Revoked ${formatRelativeTime(feed.revoked_at as string)}` : feed.last_used_at ? `Last read ${formatRelativeTime(feed.last_used_at)}` : "Not read by a calendar app yet"}
        </p>
      </div>
      <div className="flex items-center gap-2">
        {revoked && <ToneBadge tone="neutral">Revoked</ToneBadge>}
        <Button variant="outline" size="sm" className="h-8" onClick={() => onRevoke(feed)} aria-label={revoked ? `Remove ${feed.name}` : `Revoke ${feed.name}`}>
          {revoked ? "Remove" : "Revoke"}
        </Button>
      </div>
    </li>
  );
}

export function CalendarFeeds() {
  const queryClient = useQueryClient();
  const feeds = useQuery({ queryKey: notifyKeys.feeds, queryFn: notifyApi.feeds, retry: false });
  const [created, setCreated] = useState<CreatedFeed | null>(null);
  const [revoking, setRevoking] = useState<CalendarFeedView | null>(null);
  const revoke = useMutation({
    mutationFn: (feed: CalendarFeedView) => notifyApi.revokeFeed(feed.id),
    onSuccess: (_, feed) => {
      void queryClient.invalidateQueries({ queryKey: notifyKeys.feeds });
      toast.success(feed.revoked_at ? `Removed ${feed.name}.` : `Revoked ${feed.name}: calendar apps can’t read it any more.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t revoke the feed.")),
  });
  const items = feeds.data?.items ?? [];
  return (
    <div className="grid gap-3" data-testid="calendar-feeds">
      <p className="text-sm text-muted-foreground">
        Subscribe to your release calendar from another calendar app. A feed shows releases with a known day, from a month ago to a year ahead, as you can see them in Sonara; no
        artwork and no links.
      </p>
      {feeds.isPending ? (
        <ListSkeleton rows={2} />
      ) : feeds.isError ? (
        <ErrorState error={feeds.error} title="Couldn’t load your calendar feeds" onRetry={() => void feeds.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState title="No calendar feeds yet" description="Make one below and add its address to your calendar app." />
      ) : (
        <ul className="divide-y rounded-2xl border bg-card" aria-label="Your calendar feeds">
          {items.map((f) => (
            <FeedRow key={f.id} feed={f} onRevoke={setRevoking} />
          ))}
        </ul>
      )}
      <NewFeedForm onCreated={setCreated} />
      <NewFeedDialog feed={created} onClose={() => setCreated(null)} />
      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(open) => !open && setRevoking(null)}
        title={revoking?.revoked_at ? `Remove ${revoking?.name ?? "this feed"} from the list?` : `Revoke ${revoking?.name ?? "this feed"}?`}
        description={revoking?.revoked_at ? "It already stopped working; this only removes it from the list." : "Calendar apps subscribed to it stop getting updates at once. This can’t be undone; make a new feed if you need one."}
        confirmLabel={revoking?.revoked_at ? "Remove" : "Revoke"}
        destructive={!revoking?.revoked_at}
        onConfirm={() => (revoking ? revoke.mutateAsync(revoking) : undefined)}
      />
    </div>
  );
}

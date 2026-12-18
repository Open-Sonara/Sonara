"use client";

/** One connected account: what was sent, what is wrong and what to do about it, its switches, and what wasn't sent. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, RotateCw, Unplug } from "lucide-react";
import Link from "next/link";
import { useRef, useState, type ReactNode, type RefObject } from "react";
import { toast } from "sonner";
import { focusInstead } from "@/components/blend/people/parts";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SwitchRow } from "@/components/ui/form-field";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import {
  accountLabel,
  activityText,
  retriedText,
  scrobblingApi,
  scrobblingKeys,
  stateOf,
  type NotSentItem,
  type ScrobbleAccount,
  type ScrobbleSwitches,
  type Scrobbling,
} from "@/lib/scrobbling/scrobbling";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";

interface SwitchText {
  name: keyof ScrobbleSwitches;
  title: string;
  description: (account: ScrobbleAccount) => string;
}

const SWITCHES: SwitchText[] = [
  {
    name: "paused",
    title: "Pause",
    description: () =>
      "Nothing is sent while this is on, and what you play meanwhile isn’t sent later. Plays that were already waiting go out when you turn it off.",
  },
  { name: "now_playing", title: "Show what’s playing now", description: (a) => `Tells ${a.name} when a track starts, so your page there shows it.` },
  { name: "include_private", title: "Include private sessions", description: () => "Off: what you play in a private session isn’t sent." },
  {
    name: "include_subsonic",
    title: "Include plays from Subsonic apps",
    description: () =>
      "Most Subsonic apps can send plays to these services themselves. Turn this on only if yours doesn’t, or every play arrives twice.",
  },
  { name: "include_explicit", title: "Include explicit tracks", description: () => "Off: tracks marked as explicit aren’t sent." },
  {
    name: "sync_loved",
    title: "Keep loved tracks in step",
    description: (a) =>
      a.service === "lastfm"
        ? "Tracks you like or no longer like here are loved or unloved there. Last.fm allows this only when the owner of this server’s API key has Last.fm Pro."
        : "Tracks you like or no longer like here are loved or unloved there. Only tracks with a MusicBrainz ID can be.",
  },
];

function Panel({ label, children, testId }: { label: string; children: ReactNode; testId: string }) {
  const [open, setOpen] = useState(false);
  return (
    <Collapsible open={open} onOpenChange={setOpen} className="grid min-w-0 border-t pt-2" data-testid={testId}>
      <CollapsibleTrigger asChild>
        <button
          type="button"
          className="flex min-h-9 items-center justify-between gap-2 rounded-lg px-2 text-left text-sm font-medium outline-none hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring"
        >
          {label}
          <ChevronDown
            className={cn("size-4 shrink-0 text-muted-foreground transition-transform motion-reduce:transition-none", open && "rotate-180")}
            aria-hidden
          />
        </button>
      </CollapsibleTrigger>
      <CollapsibleContent className="min-w-0 px-2 pt-1">{children}</CollapsibleContent>
    </Collapsible>
  );
}

function Switches({ account }: { account: ScrobbleAccount }) {
  const queryClient = useQueryClient();
  const change = useMutation({
    mutationFn: (changes: Partial<ScrobbleSwitches>) => scrobblingApi.change(account.id, changes),
    onSuccess: (saved) => {
      queryClient.setQueryData<Scrobbling>(
        scrobblingKeys.overview,
        (data) => data && { ...data, accounts: data.accounts.map((a) => (a.id === saved.id ? saved : a)) },
      );
      void queryClient.invalidateQueries({ queryKey: scrobblingKeys.notSent(account.id) });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the setting.")),
  });
  const shown = { ...account, ...(change.isPending ? change.variables : {}) };
  return (
    <div className="divide-y">
      {SWITCHES.map(({ name, title, description }) => (
        <SwitchRow
          key={name}
          title={title}
          description={description(account)}
          control={(p) => (
            <Switch {...p} checked={shown[name]} disabled={change.isPending} onCheckedChange={(on) => change.mutate({ [name]: on })} />
          )}
        />
      ))}
    </div>
  );
}

function NotSentRow({ item, onRetry, busy }: { item: NotSentItem; onRetry: () => void; busy: boolean }) {
  const title = item.title ?? "Unknown track";
  return (
    <li className="flex min-w-0 flex-wrap items-start justify-between gap-2 py-2.5" data-testid="scrobble-not-sent">
      <div className="grid min-w-0 flex-1 basis-56 gap-0.5 text-sm">
        <span className="font-medium break-words">
          {item.track_id ? (
            <Link href={`/tracks/${item.track_id}`} className="underline-offset-4 hover:underline">
              {title}
            </Link>
          ) : (
            title
          )}
          {item.artist && <span className="font-normal text-muted-foreground"> by {item.artist}</span>}
        </span>
        <span className="text-xs text-muted-foreground">
          {item.kind === "love" ? "Loved track" : "Played"} · {formatDateTime(item.started_at)}
        </span>
        <span className="text-[0.8rem] text-pretty">{item.reason}</span>
      </div>
      {item.can_retry && (
        <Button size="sm" variant="ghost" onClick={onRetry} disabled={busy}>
          <RotateCw aria-hidden /> Send again<span className="sr-only">: {title}</span>
        </Button>
      )}
    </li>
  );
}

function NotSent({ account }: { account: ScrobbleAccount }) {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: scrobblingKeys.notSent(account.id), queryFn: () => scrobblingApi.notSent(account.id) });
  const retry = useMutation({
    mutationFn: (ids?: string[]) => scrobblingApi.retry(account.id, ids),
    onSuccess: (result) => {
      if (result.retried) toast.success(retriedText(result));
      else toast.info(retriedText(result));
      void queryClient.invalidateQueries({ queryKey: scrobblingKeys.all });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t send them again.")),
  });
  if (list.isPending) return <ListSkeleton rows={2} />;
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load what wasn’t sent" onRetry={() => void list.refetch()} />;
  const retryable = list.data.filter((i) => i.can_retry).length;
  return (
    <div className="grid gap-2">
      <p className="text-xs text-pretty text-muted-foreground">
        Kept for 30 days. When a name was refused, correct the track first: it’s sent again with the names it has then.
      </p>
      <ul className="divide-y" aria-label={`Not sent to ${accountLabel(account)}`}>
        {list.data.map((item) => (
          <NotSentRow key={item.id} item={item} busy={retry.isPending} onRetry={() => retry.mutate([item.id])} />
        ))}
      </ul>
      {account.not_sent > list.data.length && (
        <p className="text-xs text-muted-foreground">These are the latest {list.data.length.toLocaleString()}.</p>
      )}
      {retryable > 1 && (
        <div>
          <Button size="sm" variant="outline" onClick={() => retry.mutate(undefined)} disabled={retry.isPending}>
            <RotateCw aria-hidden /> {retry.isPending ? "Sending…" : "Send all again"}
          </Button>
        </div>
      )}
    </div>
  );
}

export function AccountCard({
  account,
  onReconnect,
  list,
}: {
  account: ScrobbleAccount;
  onReconnect: () => void;
  /** Takes the focus when this card is gone. */
  list: RefObject<HTMLElement | null>;
}) {
  const queryClient = useQueryClient();
  const [leaving, setLeaving] = useState(false);
  const leave = useRef<HTMLButtonElement>(null);
  const state = stateOf(account);
  const label = accountLabel(account);
  const check = useMutation({
    mutationFn: () => scrobblingApi.check(account.id),
    onSuccess: () => {
      toast.success(`Trying ${account.name} again`);
      void queryClient.invalidateQueries({ queryKey: scrobblingKeys.all });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t try again.")),
  });
  const disconnect = async () => {
    try {
      await scrobblingApi.disconnect(account.id);
      toast.success(`Disconnected ${label}`);
      // waited for, so the card is gone when the dialog closes and the focus goes to the list
      await queryClient.invalidateQueries({ queryKey: scrobblingKeys.all });
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t disconnect the account."));
      throw error;
    }
  };
  return (
    <li className="grid min-w-0 gap-3 rounded-xl border bg-background/40 p-4" data-testid="scrobble-account">
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-3">
        <div className="grid min-w-0 gap-1">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <h3 className="min-w-0 text-sm font-semibold break-words">
              {account.external_user} <span className="font-normal text-muted-foreground">on {account.name}</span>
            </h3>
            <ToneBadge tone={state.tone}>{state.label}</ToneBadge>
          </div>
          <p className="text-sm text-muted-foreground" data-testid="scrobble-activity">
            {activityText(account)}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {account.state === "disconnected" && (
            <Button size="sm" onClick={onReconnect}>
              Connect again<span className="sr-only">: {label}</span>
            </Button>
          )}
          {account.state === "retrying" && (
            <Button size="sm" variant="outline" onClick={() => check.mutate()} disabled={check.isPending}>
              <RotateCw aria-hidden /> Try now<span className="sr-only">: {label}</span>
            </Button>
          )}
          <Button ref={leave} size="sm" variant="ghost" className="text-destructive" onClick={() => setLeaving(true)}>
            <Unplug aria-hidden /> Disconnect<span className="sr-only">: {label}</span>
          </Button>
        </div>
      </div>
      {account.problem && (account.state === "retrying" || account.state === "disconnected") && (
        <p
          className={cn(
            "rounded-lg border p-3 text-sm text-pretty",
            account.state === "disconnected" ? "border-destructive/30 bg-destructive/10" : "border-warning/40 bg-warning/10",
          )}
          data-testid="scrobble-problem"
        >
          {account.problem}
          {account.retry_at && ` Next try: ${formatDateTime(account.retry_at)}.`}
        </p>
      )}
      <div className="grid min-w-0 gap-1">
        <Panel label={`What ${account.name} gets`} testId="scrobble-switches">
          <Switches account={account} />
        </Panel>
        {account.not_sent > 0 && (
          <Panel label={`Not sent (${account.not_sent.toLocaleString()})`} testId="scrobble-refused">
            <NotSent account={account} />
          </Panel>
        )}
      </div>
      <ConfirmDialog
        open={leaving}
        onOpenChange={setLeaving}
        title={`Disconnect ${label}?`}
        description={`Sonara forgets the sign-in${account.waiting ? ` and the ${account.waiting.toLocaleString()} waiting` : ""}. Plays ${account.name} already has stay there.`}
        confirmLabel="Disconnect"
        destructive
        onConfirm={disconnect}
        onCloseAutoFocus={(event) => focusInstead(event, leave.current, list.current)}
      />
    </li>
  );
}

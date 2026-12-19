"use client";

/**
 * Sonara Insights (Phase 43, 58.41), W5: everything somebody shares, in one list: with people here, behind links and on other
 * websites. Each row says what it is, who has it or how often it was opened, and until when; "Stop sharing" ends it at once.
 * One that has stopped stays in the list, marked, until it's taken off.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Code2, Link2, MoreHorizontal, Pencil, Users } from "lucide-react";
import { useRef, useState, type ReactNode, type RefObject } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { roleLabel } from "@/lib/auth/permissions";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { embedsApi, linksApi, sharesApi } from "@/lib/insights/w5/api";
import { sharingKeys } from "@/lib/insights/w5/keys";
import type { Embed, InsightsLink, LinkState, Share } from "@/lib/insights/w5/types";
import { CARD_KINDS, delayText, embedName, endText, isOver, linkName, linkNature, SHARE_KINDS, STATES, usedText, withWhom } from "@/lib/insights/w5/words";
import { formatDay } from "@/lib/stats/stats";
import { formatDate } from "@/lib/utils/format";
import { EmbedDialog, EmbedLines } from "../cards/embed-dialog";
import { Note } from "../parts";
import { type Until, untilInstant, UntilField } from "../sharing/fields";
import { useFocusReturn } from "@/components/ui/use-focus-return";

function State({ state }: { state: LinkState }) {
  return <ToneBadge tone={state === "outdated" || state === "private" || state === "off" ? "warning" : "neutral"}>{STATES[state].label}</ToneBadge>;
}

/** One thing that is shared. `lines`: who has it, how it was used, until when. */
function Row({ icon: Icon, title, kind, lines, state, menu, onStop, busy, testId }: { icon: typeof Users; title: string; kind: string; lines: string[]; state: LinkState; menu?: ReactNode; onStop: () => void; busy: boolean; testId: string }) {
  const over = isOver(state);
  return (
    <li className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border p-3" data-testid={testId} data-state={state}>
      <Icon className="size-4 shrink-0 self-start text-muted-foreground max-sm:hidden sm:mt-1" aria-hidden />
      <div className="grid min-w-0 flex-1 basis-60 gap-0.5">
        <p className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <span className="min-w-0 text-sm font-medium break-words" dir="auto">
            {title}
          </span>
          {state !== "active" && <State state={state} />}
        </p>
        <p className="text-xs text-pretty text-muted-foreground">{[kind, ...lines].filter(Boolean).join(" · ")}</p>
        {STATES[state].detail && <p className="text-xs text-pretty">{STATES[state].detail}</p>}
      </div>
      <div className="flex shrink-0 items-center gap-1">
        <Button variant="outline" size="sm" onClick={onStop} disabled={busy} aria-label={over ? `Take off the list: “${title}”` : `Stop sharing “${title}”`} data-testid="stop-sharing">
          {over ? "Take off the list" : "Stop sharing"}
        </Button>
        {menu}
      </div>
    </li>
  );
}

function Group({ id, title, hint, headingRef, children }: { id: string; title: string; hint?: ReactNode; headingRef: RefObject<HTMLHeadingElement | null>; children: ReactNode }) {
  return (
    <section className="grid gap-3" aria-labelledby={id}>
      <div className="grid gap-0.5">
        <h3 id={id} ref={headingRef} tabIndex={-1} className="text-base font-semibold outline-none">
          {title}
        </h3>
        {hint && <p className="text-sm text-pretty text-muted-foreground">{hint}</p>}
      </div>
      {children}
    </section>
  );
}

/**
 * Stopping, with a question first; taking one off the list that is over needs none. The server does the two one after the
 * other, so one whose time ran out is stopped and taken off at once. `after`: where focus goes when the row is gone.
 */
function useStopping<T extends { id: string; state: LinkState }>(remove: (id: string) => Promise<T | null>, key: readonly unknown[], after: RefObject<HTMLElement | null>) {
  const queryClient = useQueryClient();
  const [asked, setAsked] = useState<T | null>(null);
  const run = useMutation({
    mutationFn: async (item: T) => {
      const left = await remove(item.id);
      return left && isOver(item.state) ? remove(item.id) : left;
    },
    onSuccess: (left) => {
      void queryClient.invalidateQueries({ queryKey: key });
      if (left) toast.success("Not shared any more");
      else after.current?.focus(); // its row is gone
    },
    onError: (error) => void toast.error(errorMessage(error, "Couldn’t stop sharing it.")),
  });
  return { asked, setAsked, busy: run.isPending, run, stop: (item: T) => (isOver(item.state) ? run.mutate(item) : setAsked(item)) };
}

function StopDialog<T extends { id: string; state: LinkState }>({ stopping, name, description }: { stopping: ReturnType<typeof useStopping<T>>; name: (item: T) => string; description: string }) {
  const { asked, setAsked, run } = stopping;
  const focus = useFocusReturn();
  // While the dialog closes, it still says what it was about.
  const [last, setLast] = useState<T | null>(null);
  if (asked && asked !== last) setLast(asked);
  const about = asked ?? last;
  return <ConfirmDialog {...focus} open={asked !== null} onOpenChange={(open) => !open && setAsked(null)} title={about ? `Stop sharing “${name(about)}”?` : ""} description={description} confirmLabel="Stop sharing" destructive onConfirm={() => run.mutateAsync(asked!)} />;
}

function More({ query }: { query: { hasNextPage: boolean; isFetchingNextPage: boolean; fetchNextPage: () => unknown } }) {
  if (!query.hasNextPage) return null;
  return (
    <Button variant="outline" className="justify-self-start" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
      {query.isFetchingNextPage ? "Loading…" : "Show more"}
    </Button>
  );
}

const Loading = ({ what }: { what: string }) => (
  <LoadingRegion label={`Loading ${what}`}>
    <ListSkeleton rows={2} />
  </LoadingRegion>
);

function Shares() {
  const heading = useRef<HTMLHeadingElement>(null);
  const shares = useInfiniteQuery({ queryKey: [...sharingKeys.shares, "all"], queryFn: ({ pageParam }) => sharesApi.list(pageParam), initialPageParam: null as string | null, getNextPageParam: (page) => page.next_cursor });
  const stopping = useStopping<Share>(sharesApi.remove, sharingKeys.shares, heading);
  const roles = new Map(shares.data?.pages[0]?.roles.map((r) => [r.code, r.name]));
  const items = shares.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <Group id="shares-people" title="With people here" headingRef={heading} hint="They open it signed in. A report, a dashboard or a card is a copy as it was then.">
      {shares.isPending ? (
        <Loading what="your shares" />
      ) : shares.isError ? (
        <ErrorState error={shares.error} title="Couldn’t load your shares" onRetry={() => void shares.refetch()} />
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">You share nothing with people here.</p>
      ) : (
        <ul className="grid gap-2">
          {items.map((s) => (
            <Row
              key={s.id}
              icon={Users}
              testId="share-row"
              title={s.title}
              kind={SHARE_KINDS[s.kind]}
              state={s.state}
              lines={[withWhom(s.people, s.role, (code) => roles.get(code) ?? roleLabel(code)), `since ${formatDate(s.created_at)}`, ...(s.state === "active" ? [endText(s.expires_at)] : [])]}
              onStop={() => stopping.stop(s)}
              busy={stopping.busy}
            />
          ))}
        </ul>
      )}
      <More query={shares} />
      <StopDialog stopping={stopping} name={(s) => s.title} description="Whoever has it can’t open it any more, and the copy is deleted. What somebody wrote down or saved as a picture stays with them." />
    </Group>
  );
}

function ChangeLink({ link, maxDays, onClose }: { link: InsightsLink; maxDays: number; onClose: () => void }) {
  const focus = useFocusReturn();
  const queryClient = useQueryClient();
  const [label, setLabel] = useState(link.label);
  const [until, setUntil] = useState<Until>({ choice: "day", day: link.expires_at?.slice(0, 10) ?? "" });
  const ends = untilInstant(until, maxDays);
  const same = until.choice === "day" && until.day === link.expires_at?.slice(0, 10);
  const save = useMutation({
    mutationFn: () => linksApi.update(link.id, { label: label.trim(), ...(same ? {} : { expires_at: ends }) }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: sharingKeys.links });
      toast.success("Link changed");
      onClose();
    },
    onError: () => {},
  });
  return (
    <Dialog open onOpenChange={(open) => !open && !save.isPending && onClose()}>
      <DialogContent className="sm:max-w-md" {...focus}>
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (same || ends) save.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle className="break-words" dir="auto">
              Change “{linkName(link)}”
            </DialogTitle>
            <DialogDescription>Its address stays the same, and so does what it shows.</DialogDescription>
          </DialogHeader>
          <FormField label="Name for your list" hint="Only you see it.">
            {(c) => <Input {...c} value={label} maxLength={120} onChange={(e) => setLabel(e.target.value)} autoComplete="off" />}
          </FormField>
          <UntilField value={until} onChange={setUntil} maxDays={maxDays} />
          {save.isError && <ErrorState error={save.error} title="Couldn’t change the link" />}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={save.isPending || (!same && !ends)}>
              {save.isPending ? "Saving…" : "Save"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function Links() {
  const heading = useRef<HTMLHeadingElement>(null);
  const [changing, setChanging] = useState<InsightsLink | null>(null);
  const links = useInfiniteQuery({ queryKey: [...sharingKeys.links, "all"], queryFn: ({ pageParam }) => linksApi.list(pageParam), initialPageParam: null as string | null, getNextPageParam: (page) => page.next_cursor });
  const stopping = useStopping<InsightsLink>(linksApi.remove, sharingKeys.links, heading);
  const canChange = useInsightsStatus().data?.can_create === true;
  const first = links.data?.pages[0];
  const items = links.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <Group id="shares-links" title="With a link" headingRef={heading} hint="Everybody who has the address can open it, without an account. The address itself was only shown when the link was made.">
      {first && !first.available && <Note testId="links-unavailable">{first.reason} {items.length > 0 && "Your links open nothing until then."}</Note>}
      {links.isPending ? (
        <Loading what="your links" />
      ) : links.isError ? (
        <ErrorState error={links.error} title="Couldn’t load your links" onRetry={() => void links.refetch()} />
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">You have no links.</p>
      ) : (
        <ul className="grid gap-2">
          {items.map((l) => (
            <Row
              key={l.id}
              icon={Link2}
              testId="link-row"
              title={linkName(l)}
              kind={linkNature(l)}
              state={l.state}
              lines={[`made ${formatDate(l.created_at)}`, usedText(l, formatDay), ...(l.state === "revoked" ? [] : [endText(l.expires_at)])]}
              onStop={() => stopping.stop(l)}
              busy={stopping.busy}
              menu={
                canChange && !["expired", "revoked"].includes(l.state) ? (
                  <Button variant="ghost" size="icon-sm" aria-label={`Change “${linkName(l)}”`} onClick={() => setChanging(l)}>
                    <Pencil aria-hidden />
                  </Button>
                ) : undefined
              }
            />
          ))}
        </ul>
      )}
      <More query={links} />
      <StopDialog stopping={stopping} name={linkName} description="Its address opens nothing from now on. It can’t be turned on again: you’d make a new link." />
      {changing && <ChangeLink key={changing.id} link={changing} maxDays={first?.max_days ?? 365} onClose={() => setChanging(null)} />}
    </Group>
  );
}

function Embeds() {
  const focus = useFocusReturn();
  const heading = useRef<HTMLHeadingElement>(null);
  const [open, setOpen] = useState<{ embed: Embed; what: "lines" | "change" } | null>(null);
  const embeds = useQuery({ queryKey: sharingKeys.embeds, queryFn: embedsApi.list });
  const stopping = useStopping<Embed>(embedsApi.remove, sharingKeys.embeds, heading);
  const canChange = useInsightsStatus().data?.can_create === true;
  const items = embeds.data?.items ?? [];
  if (embeds.isSuccess && items.length === 0) return null;
  return (
    <Group id="shares-embeds" title="On other websites" headingRef={heading} hint="Cards you put on a page. Everybody who opens the page sees them.">
      {embeds.isPending ? (
        <Loading what="your cards on other websites" />
      ) : embeds.isError ? (
        <ErrorState error={embeds.error} title="Couldn’t load your cards on other websites" onRetry={() => void embeds.refetch()} />
      ) : (
        <ul className="grid gap-2">
          {items.map((e) => (
            <Row
              key={e.id}
              icon={Code2}
              testId="embed-row"
              title={embedName(e)}
              kind={e.options ? `${CARD_KINDS[e.options.card.kind]}, ${delayText(e.options.delay_days)}` : "Card"}
              state={e.state}
              lines={[e.allowed_domains.length > 0 ? `only on ${e.allowed_domains.join(", ")}` : "on every site", e.last_used_on ? `last shown on ${formatDay(e.last_used_on)}` : "not shown yet", ...(e.state === "revoked" ? [] : [endText(e.expires_at)])]}
              onStop={() => stopping.stop(e)}
              busy={stopping.busy}
              menu={
                e.state !== "revoked" && e.options ? (
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <Button variant="ghost" size="icon-sm" aria-label={`More for “${embedName(e)}”`}>
                        <MoreHorizontal aria-hidden />
                      </Button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end">
                      <DropdownMenuItem onSelect={() => setOpen({ embed: e, what: "lines" })}>Lines to copy</DropdownMenuItem>
                      {canChange && <DropdownMenuItem onSelect={() => setOpen({ embed: e, what: "change" })}>Change</DropdownMenuItem>}
                    </DropdownMenuContent>
                  </DropdownMenu>
                ) : undefined
              }
            />
          ))}
        </ul>
      )}
      <StopDialog stopping={stopping} name={embedName} description="Pages that show it have an empty place from now on. It can’t be turned on again: you’d make a new one." />
      {open?.what === "lines" && (
        <Dialog open onOpenChange={(next) => !next && setOpen(null)}>
          <DialogContent className="sm:max-w-lg" {...focus}>
            <DialogHeader>
              <DialogTitle className="break-words" dir="auto">
                Put “{embedName(open.embed)}” on a page
              </DialogTitle>
              <DialogDescription>Its address opens this card and nothing else.</DialogDescription>
            </DialogHeader>
            <EmbedLines embed={open.embed} />
          </DialogContent>
        </Dialog>
      )}
      {open?.what === "change" && open.embed.options && <EmbedDialog key={open.embed.id} embed={open.embed} card={open.embed.options.card} design={open.embed.options.design} name={embedName(open.embed)} onClose={() => setOpen(null)} />}
    </Group>
  );
}

export function MyShares() {
  return (
    <div className="grid gap-8" data-testid="my-shares">
      <Shares />
      <Links />
      <Embeds />
    </div>
  );
}

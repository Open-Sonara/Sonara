"use client";

/**
 * Sonara Blend (Phase 42), W2: `/blends/[id]/discoveries`, music new to everyone in a Blend: why it was found and where
 * it is (in the library, stored remotely, or outside it), likes so far (in totals), and what each person can do with it:
 * play or preview it, open it where it's known, like or dislike it, save it for later, add it to a collection, add it to
 * the playlist or suggest it, request it (saying first what happens under their own permissions), or turn it down for
 * the Blend and also for themselves. A search runs after new playlists and on request; providers that didn't answer are
 * notes, from the last search.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, Check, ExternalLink, Eye, FolderPlus, Pause, Play, Plus, Search, Undo2, Wand2 } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { toast } from "sonner";
import { useBlend } from "@/components/blend/blend-shell";
import { SaveToCollectionDialog } from "@/components/blend/collections/save-dialog";
import { jobActive, JobStatus } from "@/components/blend/shared/job-status";
import { BlendWarnings } from "@/components/blend/shared/warnings";
import { BallotLine, itemTitle } from "@/components/blend/votes/ballot";
import { usePreview } from "@/components/discovery/external-items";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { EmptyState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { blendsApi, retryBlends } from "@/lib/blend/api";
import { collectionsApi } from "@/lib/blend/collections";
import { DISCOVERY_FILTERS, discoveriesApi, discoveryKeys, likesText, requestDone, requestPlan, statusText, whereText, type Discovery, type DiscoveryFilter } from "@/lib/blend/discoveries";
import { isPlayableItem, playItems } from "@/lib/blend/items";
import { blendKeys } from "@/lib/blend/keys";
import { playlistApi, retryAt } from "@/lib/blend/playlist";
import type { BlendDetail, BlendJob, BlendWarning } from "@/lib/blend/types";
import { ballotMap, votesApi, voteKeys } from "@/lib/blend/votes";
import { useShown } from "@/lib/insights/use-shown";
import { formatDateTime } from "@/lib/utils/format";
import { ClosedNote, isClosed, PageSection, QueryProblem } from "../music/page-parts";
import { useFollowedJob } from "../music/use-job";
import { problemText } from "../playlist/track-dialogs";

/** The warnings of the last search for discoveries that finished (providers that didn't answer). */
export function lastSearchWarnings(jobs: readonly BlendJob[]): BlendWarning[] {
  const last = jobs.find((j) => j.kind === "discover" && (j.status === "completed" || j.status === "failed"));
  const warnings = last?.result?.warnings;
  return Array.isArray(warnings) ? warnings.filter((w): w is BlendWarning => Boolean(w && typeof w === "object" && "code" in w && "message" in w)) : [];
}

export function BlendDiscoveriesPage() {
  const blend = useBlend();
  const queryClient = useQueryClient();
  const [filter, setFilter] = useState<DiscoveryFilter>("open");
  const [started, setStarted] = useState<BlendJob | null>(null);
  const [tooSoon, setTooSoon] = useState<string | null>(null);
  const list = useInfiniteQuery({
    queryKey: discoveryKeys.list(blend.id, filter),
    queryFn: ({ pageParam }) => discoveriesApi.list(blend.id, filter, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    retry: retryBlends,
  });
  const jobs = useQuery({ queryKey: [...blendKeys.jobs(blend.id), "w2-discover"], queryFn: () => blendsApi.jobs(blend.id, 30), retry: false });
  const items = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const keys = useMemo(() => [...new Set(items.map((i) => i.key))].slice(0, 200), [items]);
  const shown = useShown("blend", `blend:${blend.id}`, items.length);
  const votes = useQuery({ queryKey: voteKeys.some(blend.id, keys), queryFn: () => votesApi.votes(blend.id, keys), enabled: keys.length > 0, retry: retryBlends });
  const ballots = useMemo(() => ballotMap(votes.data), [votes.data]);
  const followed = useFollowedJob(blend.id, started, (job) => {
    void queryClient.invalidateQueries({ queryKey: blendKeys.discoveries(blend.id) });
    void queryClient.invalidateQueries({ queryKey: blendKeys.jobs(blend.id) });
    if (job.status === "completed") toast.success("The search for new music is done.");
  });
  const search = useMutation({
    mutationFn: () => discoveriesApi.search(blend.id),
    onSuccess: ({ job }) => {
      setTooSoon(null);
      setStarted(job);
    },
    onError: (error) => {
      const at = retryAt(error);
      if (at) setTooSoon(at);
      else toast.error(problemText(error, "Couldn’t start a search."));
    },
  });
  const first = list.data?.pages[0];
  const job = followed && (jobActive(followed) || followed.status === "failed") ? followed : (first?.job ?? null);
  const closed = isClosed(blend);
  const canSearch = !closed && blend.access.generate;
  const warnings = lastSearchWarnings(jobs.data?.items ?? []);
  return (
    <div className="grid min-w-0 gap-6">
      <ClosedNote blend={blend} />
      <PageSection
        title="Discoveries"
        headingId="blend-discoveries-heading"
        description="Music that’s new to everyone in this Blend: why it was found, and where it is. Nobody here learns what you save, request or turn down for yourself."
        actions={
          canSearch && (
            <Button variant="outline" size="sm" disabled={search.isPending || jobActive(job)} onClick={() => search.mutate()} data-testid="blend-discover">
              <Wand2 aria-hidden /> Look for new music
            </Button>
          )
        }
        testId="blend-discoveries"
      >
        <JobStatus job={job} />
        {tooSoon && <p className="text-xs text-muted-foreground">Sonara just looked. You can ask again from {formatDateTime(tooSoon)}.</p>}
        <BlendWarnings warnings={warnings} label="About the last search" />
        <div role="group" aria-label="Show" className="flex flex-wrap gap-1.5">
          {DISCOVERY_FILTERS.map((f) => (
            <Button key={f.id} variant={filter === f.id ? "secondary" : "ghost"} size="sm" aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}>
              {f.label}
            </Button>
          ))}
        </div>
        {list.isPending ? (
          <ListSkeleton rows={4} />
        ) : list.isError ? (
          <QueryProblem error={list.error} title="Couldn’t load the discoveries" onRetry={() => void list.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState
            icon={Search}
            title={filter === "open" ? "No discoveries yet" : "Nothing here"}
            description={
              filter === "open"
                ? canSearch
                  ? "Sonara looks after each new playlist, at most once a day. You can ask it to look now."
                  : "Sonara looks after each new playlist, at most once a day."
                : "No discovery is in this state."
            }
            className="max-w-3xl"
          />
        ) : (
          <ul ref={shown} className="grid gap-3" aria-label="Discoveries" data-testid="blend-discovery-list">
            {items.map((d) => (
              <DiscoveryCard key={d.id} blend={blend} item={d} canReject={first?.can_reject ?? false} ballot={ballots.get(d.key)} rule={votes.data?.rule ?? null} />
            ))}
          </ul>
        )}
        {(first?.hidden ?? 0) > 0 && (
          <p className="text-xs text-muted-foreground">{first?.hidden === 1 ? "1 discovery is" : `${first?.hidden.toLocaleString("en-US")} discoveries are`} hidden by your library restrictions.</p>
        )}
        {list.hasNextPage && (
          <Button variant="outline" size="sm" className="justify-self-start" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
            {list.isFetchingNextPage ? "Loading…" : "Show more"}
          </Button>
        )}
      </PageSection>
    </div>
  );
}

function DiscoveryCard({ blend, item, canReject, ballot, rule }: { blend: BlendDetail; item: Discovery; canReject: boolean; ballot: Parameters<typeof BallotLine>[0]["ballot"]; rule: Parameters<typeof BallotLine>[0]["rule"] }) {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const ids = useId();
  const preview = usePreview();
  const [collecting, setCollecting] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const closed = isClosed(blend);
  const title = itemTitle(item);
  const outsideLibrary = item.availability.code === "external" || item.availability.code === "unavailable";
  const plan = requestPlan(user);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: blendKeys.discoveries(blend.id) });
    void queryClient.invalidateQueries({ queryKey: blendKeys.votes(blend.id) });
  };
  const act = useMutation({
    mutationFn: async (what: "save" | "request" | "add" | "suggest" | "watch" | "unreject") => {
      switch (what) {
        case "save":
          await discoveriesApi.save(blend.id, item.id);
          return "Saved for later, on your wishlist.";
        case "request":
          return requestDone(await discoveriesApi.request(blend.id, item.id));
        case "add": {
          const answer = await playlistApi.add(blend.id, { recording_keys: [item.key] });
          const skipped = answer.skipped.find((s) => s.key === item.key);
          if (skipped) throw new Error(`It can’t come in: ${skipped.reason}`);
          void queryClient.invalidateQueries({ queryKey: blendKeys.tracks(blend.id) });
          return "It’s in the playlist, under “Added by people”.";
        }
        case "suggest": {
          const row = await votesApi.suggest(blend.id, { recording_key: item.key });
          return row.status === "approved" ? "Approved: it’s in the playlist." : "Suggested. It’s in Votes and suggestions.";
        }
        case "watch": {
          const answer = await collectionsApi.watch(blend.id, [item.key]);
          void queryClient.invalidateQueries({ queryKey: blendKeys.collections(blend.id) });
          return answer.added > 0 ? "It’s on the Blend’s watchlist." : "It was on the watchlist already.";
        }
        case "unreject":
          await discoveriesApi.unreject(blend.id, item.id);
          return "It’s a discovery here again.";
      }
    },
    onSuccess: (message) => {
      toast.success(message);
      refresh();
    },
    onError: (error) => toast.error(problemText(error, "Couldn’t do that.")),
  });
  const likes = likesText(item.votes);
  const art = item.outside?.artwork_url ?? item.track?.artwork_url ?? null;
  const previewUrl = item.outside?.preview_url ?? null;
  const open = item.status !== "rejected";
  return (
    <li className="grid min-w-0 gap-3 rounded-xl border p-3 sm:grid-cols-[auto_minmax(0,1fr)] sm:p-4" data-testid="blend-discovery">
      <Artwork src={art} size={128} className="size-16" sizes="64px" />
      <div className="grid min-w-0 gap-2">
        <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
          <div className="grid min-w-0 gap-0.5">
            <p className="text-sm font-medium break-words">
              {title}
              {item.outside?.year ? <span className="font-normal text-muted-foreground"> · {item.outside.year}</span> : null}
            </p>
            <p className="text-xs text-muted-foreground" data-testid="blend-discovery-where">
              {whereText(item)} · found {item.source.label === "library" ? "in the library" : `by ${item.source.label}`}
            </p>
          </div>
          <ToneBadge tone={item.status === "rejected" ? "neutral" : item.status === "available" || item.status === "added" ? "good" : "neutral"}>{statusText(item.status)}</ToneBadge>
        </div>
        {item.reason?.text && <p className="text-sm text-pretty">{item.reason.text}</p>}
        <p className="text-xs text-muted-foreground">
          {[likes ? `${likes}.` : "No likes yet.", item.in_playlist ? "It’s in the playlist." : null, item.saved ? "It’s on your wishlist." : null].filter(Boolean).join(" ")}
        </p>
        {open && !closed && <BallotLine item={item} ballot={ballot} rule={rule} quick={blend.access.vote} blendId={blend.id} />}
        <div className="flex flex-wrap items-center gap-1.5">
          {isPlayableItem(item) && (
            <Button variant="outline" size="sm" onClick={() => playItems([item], 0, { blendId: blend.id })} aria-label={`Play ${title}`}>
              <Play aria-hidden /> Play
            </Button>
          )}
          {!isPlayableItem(item) && previewUrl && (
            <Button variant="outline" size="sm" aria-pressed={preview.playing === item.id} onClick={() => preview.toggle(item.id, previewUrl)} aria-label={`${preview.playing === item.id ? "Stop the preview of" : "Preview"} ${title}`}>
              {preview.playing === item.id ? <Pause aria-hidden /> : <Play aria-hidden />} {preview.playing === item.id ? "Stop" : "Preview"}
            </Button>
          )}
          {(item.outside?.links ?? []).map((l) => (
            <Button key={l.url} asChild variant="ghost" size="sm">
              <a href={l.url} target="_blank" rel="noopener noreferrer">
                <ExternalLink aria-hidden /> Open in {l.name}
                <span className="sr-only"> (opens in a new tab)</span>
              </a>
            </Button>
          ))}
          {open && !closed && !item.in_playlist && blend.access.curate && (
            <Button variant="outline" size="sm" disabled={act.isPending} onClick={() => act.mutate("add")}>
              <Plus aria-hidden /> Add to the playlist
            </Button>
          )}
          {open && !closed && !item.in_playlist && !blend.access.curate && blend.access.suggest && (
            <Button variant="outline" size="sm" disabled={act.isPending} onClick={() => act.mutate("suggest")}>
              <Plus aria-hidden /> Suggest it
            </Button>
          )}
          {hasPermission(user, "collections.use") && (
            <Button variant="ghost" size="sm" onClick={() => setCollecting(true)}>
              <FolderPlus aria-hidden /> Add to a collection
            </Button>
          )}
          {outsideLibrary && open && !closed && blend.access.suggest && (
            <Button variant="ghost" size="sm" disabled={act.isPending} onClick={() => act.mutate("watch")}>
              <Eye aria-hidden /> Put it on the watchlist
            </Button>
          )}
          {outsideLibrary && !item.saved && (
            <Button variant="ghost" size="sm" disabled={act.isPending} onClick={() => act.mutate("save")}>
              <Check aria-hidden /> Save for later
            </Button>
          )}
          {outsideLibrary && item.status !== "requested" && item.status !== "available" && !closed && (
            <Button variant="ghost" size="sm" disabled={act.isPending} onClick={() => act.mutate("request")} aria-describedby={`${ids}-plan`}>
              {plan.label}
            </Button>
          )}
          {open && !closed && (
            <Button variant="ghost" size="sm" onClick={() => setRejecting(true)}>
              <Ban aria-hidden /> Turn down…
            </Button>
          )}
          {!open && !closed && blend.access.vote && canReject && (
            <Button variant="ghost" size="sm" disabled={act.isPending} onClick={() => act.mutate("unreject")}>
              <Undo2 aria-hidden /> Take it back
            </Button>
          )}
        </div>
        {outsideLibrary && item.status !== "requested" && item.status !== "available" && !closed && (
          <p id={`${ids}-plan`} className="text-xs text-muted-foreground">
            {plan.note}
          </p>
        )}
      </div>
      {collecting && <SaveToCollectionDialog open={collecting} onOpenChange={setCollecting} blendId={blend.id} keys={[item.key]} what={`“${title}”`} defaultName={blend.name} />}
      {rejecting && <RejectDialog open={rejecting} onOpenChange={setRejecting} blend={blend} item={item} canReject={canReject} />}
    </li>
  );
}

function RejectDialog({ open, onOpenChange, blend, item, canReject }: { open: boolean; onOpenChange: (open: boolean) => void; blend: BlendDetail; item: Discovery; canReject: boolean }) {
  const ids = useId();
  const queryClient = useQueryClient();
  const [forBlend, setForBlend] = useState(canReject);
  const [forMe, setForMe] = useState(!canReject);
  const [error, setError] = useState<string | null>(null);
  const reject = useMutation({
    mutationFn: () => discoveriesApi.reject(blend.id, item.id, { for_blend: forBlend, for_me: forMe }),
    onSuccess: () => {
      toast.success(forBlend ? "Turned down for this Blend." : "Sonara won’t suggest it to you again.");
      void queryClient.invalidateQueries({ queryKey: blendKeys.discoveries(blend.id) });
      onOpenChange(false);
    },
    onError: (err) => setError(problemText(err, "Couldn’t turn it down.")),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <form
          className="grid gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            setError(null);
            if (!forBlend && !forMe) return setError("Choose at least one.");
            reject.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle>Turn it down</DialogTitle>
            <DialogDescription>{itemTitle(item)}. Nobody here sees who turned it down.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-3">
            {canReject && (
              <div className="flex items-start gap-2">
                <Checkbox id={`${ids}-blend`} checked={forBlend} onCheckedChange={(v) => setForBlend(v === true)} className="mt-0.5" />
                <div className="grid gap-0.5">
                  <Label htmlFor={`${ids}-blend`} className="font-normal">
                    For this Blend
                  </Label>
                  <p className="text-xs text-muted-foreground">It isn’t offered or picked here again.</p>
                </div>
              </div>
            )}
            <div className="flex items-start gap-2">
              <Checkbox id={`${ids}-me`} checked={forMe} onCheckedChange={(v) => setForMe(v === true)} className="mt-0.5" />
              <div className="grid gap-0.5">
                <Label htmlFor={`${ids}-me`} className="font-normal">
                  Also for me
                </Label>
                <p className="text-xs text-muted-foreground">Sonara doesn’t suggest it to you anywhere. The Blend isn’t told.</p>
              </div>
            </div>
          </div>
          {error && (
            <p className="text-sm text-destructive" role="alert">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={reject.isPending}>
              {reject.isPending ? "Working…" : "Turn it down"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}


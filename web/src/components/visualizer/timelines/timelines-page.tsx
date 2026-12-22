"use client";

/**
 * Sonara Visualizer (Phase 44): `/visualizer/timelines`, choreographies for one song each: your own and those others here
 * share for songs you can play. Make one for a song, import a file, switch one on or off, copy, download or delete it. The
 * editor is behind each name.
 */
import { Copy, FileDown, FileUp, ListMusic, MoreHorizontal, PencilRuler, Plus, Search, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { saveJson } from "@/lib/insights/w5/save-file";
import { cn } from "@/lib/utils";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { timelineFileName, timelinesApi, type TimelineQuery, type VizTimeline } from "@/lib/viz-app/timelines/api";
import { timelineHref } from "@/lib/viz-app/timelines/links";
import { useChangeTimeline, useCopyTimeline, useDeleteTimeline, useTimelines } from "@/lib/viz-app/timelines/use-timelines";
import { useVizCapabilities } from "@/lib/viz-app/use-visualizer";
import { ImportTimelineDialog } from "./import-dialog";
import { NewTimelineDialog } from "./new-timeline";
import { checkReason, songLine, TimelineBadges } from "./parts";


type Filter = "all" | "mine" | "shared";
const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "mine", label: "Yours" },
  { id: "shared", label: "Shared with you" },
];

function TimelineRow({ timeline, canEdit }: { timeline: VizTimeline; canEdit: boolean }) {
  const router = useRouter();
  const change = useChangeTimeline();
  const copy = useCopyTimeline();
  const remove = useDeleteTimeline();
  const [confirm, setConfirm] = useState(false);
  const reason = checkReason(timeline);
  const counts = [`${timeline.markers} marker${timeline.markers === 1 ? "" : "s"}`, `${timeline.tracks} track${timeline.tracks === 1 ? "" : "s"}`].join(" · ");
  const download = async () => {
    try {
      saveJson(await timelinesApi.export(timeline.id), timelineFileName(timeline.name));
      toast.success("Downloaded. The file says which recording it’s for; it holds no sound, no lyrics and nothing about you.");
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t download the timeline."));
    }
  };
  const makeCopy = () =>
    copy.mutate(
      { id: timeline.id },
      {
        onSuccess: (saved) => {
          toast.success(timeline.mine ? `Made “${saved.timeline.name}”. It’s off until you switch it on.` : `Made “${saved.timeline.name}”: it’s yours now and plays with the song.`, {
            action: { label: "Open", onClick: () => router.push(timelineHref(saved.timeline.id)) },
          });
        },
        onError: (error) => toast.error(errorMessage(error, "Couldn’t copy the timeline.")),
      },
    );
  return (
    <li className="flex min-w-0 items-start gap-3 p-3 sm:p-4" data-testid="viz-timeline-row" data-timeline-id={timeline.id}>
      <Artwork src={timeline.track?.artwork_url ?? null} size={64} className="size-12 max-[380px]:hidden" />
      <div className="grid min-w-0 flex-1 gap-1">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <Link href={timelineHref(timeline.id)} className="min-w-0 truncate rounded-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
            {timeline.name}
          </Link>
          <TimelineBadges timeline={timeline} />
        </div>
        <p className="truncate text-sm text-muted-foreground">{songLine(timeline.track, timeline.recording)}</p>
        <p className="text-xs text-muted-foreground">
          {counts}
          {reason ? ` · ${reason} It doesn’t play by itself until you check it.` : ""}
        </p>
      </div>
      {timeline.mine && (
        <Switch
          checked={timeline.enabled}
          disabled={!canEdit || change.isPending}
          onCheckedChange={(enabled) =>
            change.mutate(
              { timeline, changes: { enabled } },
              {
                onSuccess: () => toast.success(enabled ? `“${timeline.name}” plays with its song` : `“${timeline.name}” no longer plays by itself`),
                onError: (error) => toast.error(errorMessage(error, "Couldn’t change that.")),
              },
            )
          }
          aria-label={`${timeline.name} plays with its song`}
          className="mt-1"
          data-testid="viz-timeline-enabled"
        />
      )}
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon-sm" aria-label={`Actions for ${timeline.name}`} data-testid="viz-timeline-actions">
            <MoreHorizontal aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-52">
          <DropdownMenuItem asChild>
            <Link href={timelineHref(timeline.id)}>
              <PencilRuler aria-hidden /> {timeline.mine && canEdit ? "Open editor" : "Open"}
            </Link>
          </DropdownMenuItem>
          {canEdit && (
            <DropdownMenuItem disabled={copy.isPending} onSelect={makeCopy}>
              <Copy aria-hidden /> Make a copy
            </DropdownMenuItem>
          )}
          <DropdownMenuItem onSelect={() => void download()}>
            <FileDown aria-hidden /> Download file
          </DropdownMenuItem>
          {timeline.mine && canEdit && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuItem variant="destructive" onSelect={() => setConfirm(true)}>
                <Trash2 aria-hidden /> Delete…
              </DropdownMenuItem>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title={`Delete “${timeline.name}”?`}
        description="It’s gone for good: timelines don’t go to the recycle bin. The song and its presets stay."
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          try {
            await remove.mutateAsync(timeline.id);
            toast.success(`“${timeline.name}” deleted`);
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete the timeline."));
            throw error;
          }
        }}
      />
    </li>
  );
}

export function TimelinesPage() {
  const canEdit = useVizCapabilities().data?.can_edit ?? false;
  const [filter, setFilter] = useState<Filter>("all");
  const [text, setText] = useState("");
  const q = useDebouncedValue(text.trim(), 300);
  const [making, setMaking] = useState(false);
  const [importing, setImporting] = useState(false);
  const query: TimelineQuery = { q: q || undefined, origin: filter === "all" ? undefined : filter };
  const list = useTimelines(query);
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const searching = Boolean(q) || filter !== "all";
  return (
    <section aria-labelledby="viz-timelines-title" className="grid min-w-0 gap-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid max-w-xl gap-1">
          <h2 id="viz-timelines-title" className="text-base font-semibold tracking-tight">
            Timelines
          </h2>
          <p className="text-sm text-muted-foreground text-pretty">
            Changes of preset, colors and movement at moments of one song. A timeline of yours that is on plays whenever its song does.
          </p>
        </div>
        {canEdit && (
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => setImporting(true)} data-testid="viz-timeline-import">
              <FileUp aria-hidden /> Import a file
            </Button>
            <Button onClick={() => setMaking(true)} data-testid="viz-timeline-new">
              <Plus aria-hidden /> Make a timeline
            </Button>
          </div>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-0 flex-1 basis-56">
          <Search aria-hidden className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input value={text} onChange={(e) => setText(e.target.value)} placeholder="Find by name, song or artist" aria-label="Find a timeline" className="pl-8" data-testid="viz-timeline-search" />
        </div>
        <div role="group" aria-label="Show" className="flex gap-1">
          {FILTERS.map((f) => (
            <Button key={f.id} size="sm" variant={filter === f.id ? "secondary" : "ghost"} aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}>
              {f.label}
            </Button>
          ))}
        </div>
      </div>
      {list.isPending ? (
        <LoadingRegion label="Loading the timelines">
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : !list.data ? (
        <ErrorState error={list.error} title="Couldn’t load the timelines" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        searching ? (
          <EmptyState icon={Search} title="No timeline matches" description={q ? `Nothing is called “${q}”, and no song or artist of a timeline is.` : "There’s nothing in this list yet."} />
        ) : (
          <EmptyState
            icon={ListMusic}
            title="No timelines yet"
            description={canEdit ? "Make one for a song here, or from a song’s menu: “Visualizer timeline”." : "Timelines others share for songs you can play show up here."}
            action={
              canEdit && (
                <Button onClick={() => setMaking(true)}>
                  <Plus aria-hidden /> Make a timeline
                </Button>
              )
            }
          />
        )
      ) : (
        <>
          <ul className={cn("divide-y rounded-xl border")} data-testid="viz-timelines">
            {items.map((t) => (
              <TimelineRow key={t.id} timeline={t} canEdit={canEdit} />
            ))}
          </ul>
          {list.hasNextPage && (
            <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
              {list.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </>
      )}
      {canEdit && <NewTimelineDialog open={making} onOpenChange={setMaking} />}
      {canEdit && <ImportTimelineDialog open={importing} onOpenChange={setImporting} />}
    </section>
  );
}

"use client";

/**
 * Sonara Time Machine (Phase 41), W3: one life chapter (`/time-machine/chapters/[id]`): its name, dates, colour,
 * description, private notes, tags, image and references; what was played then (the period `chapter:<id>`), a
 * soundtrack made on request (`?soundtrack=<id>`), nostalgia recommendations and the memories that refer to it.
 * Chapters aren't a share subject on the server, so there's no Share here. Another person's chapter answers 404.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, GitCompareArrows, Pencil, SearchX, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { useSoundtrackParam } from "@/components/timemachine/eras/era-detail";
import { LinkedMemories } from "@/components/timemachine/story/linked-memories";
import { PeriodSoundtrack } from "@/components/timemachine/story/period-soundtrack";
import { PeriodStats } from "@/components/timemachine/story/period-stats";
import { RecommendationsPanel } from "@/components/timemachine/story/recommendations-panel";
import { ReferencesView } from "@/components/timemachine/story/references";
import { Button } from "@/components/ui/button";
import { VisualizerForButton } from "@/components/visualizer/neighbors/visualizer-for";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { disabledReason, retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { chapterColor, chapterKeys, chaptersApi } from "@/lib/timemachine/chapters";
import { imageSrc } from "@/lib/timemachine/images";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import { TimeMachineOff } from "../time-machine-shell";
import { ChapterFormDialog } from "./chapter-form";

function BackLink() {
  return (
    <Button asChild variant="ghost" size="sm" className="justify-self-start">
      <Link href="/time-machine/chapters">
        <ArrowLeft aria-hidden /> Life chapters
      </Link>
    </Button>
  );
}

function ChapterStatistics({ period, name, id }: { period: string; name: string; id: string }) {
  const stats = useQuery({ queryKey: timeMachineKeys.statistics(period), queryFn: () => timeMachineApi.statistics(period, 10), retry: retryUnlessDisabled });
  if (stats.isPending) return <ListSkeleton rows={2} />;
  if (stats.isError) return <ErrorState error={stats.error} title="Couldn’t load what you played then" onRetry={() => void stats.refetch()} />;
  return <PeriodStats statistics={stats.data} name={name} contextId={`chapter:${id}`} testId="timemachine-chapter-stats" />;
}

export function ChapterDetail({ id }: { id: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const chapter = useQuery({ queryKey: chapterKeys.detail(id), queryFn: () => chaptersApi.get(id), retry: retryUnlessDisabled });
  const [soundtrack, setSoundtrack] = useSoundtrackParam();
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const remove = useMutation({
    mutationFn: () => chaptersApi.remove(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: chapterKeys.all });
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.periods });
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.overview });
      toast.success("Chapter deleted");
      router.push("/time-machine/chapters");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t delete the chapter.")),
  });
  if (chapter.isPending) {
    return (
      <div className="grid gap-4">
        <BackLink />
        <ListSkeleton rows={4} />
      </div>
    );
  }
  if (chapter.isError) {
    const reason = disabledReason(chapter.error);
    if (reason) return <TimeMachineOff reason={reason} />;
    return (
      <div className="grid gap-4">
        <BackLink />
        {isApiError(chapter.error) && chapter.error.status === 404 ? (
          <EmptyState icon={SearchX} title="This chapter isn’t there" description="It may have been deleted." />
        ) : (
          <ErrorState error={chapter.error} title="Couldn’t load this chapter" onRetry={() => void chapter.refetch()} />
        )}
      </div>
    );
  }
  const c = chapter.data;
  return (
    <div className="grid min-w-0 gap-6" data-testid="timemachine-chapter">
      <BackLink />
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 gap-3">
          <span className="mt-1 h-10 w-1.5 shrink-0 rounded-full" style={{ background: chapterColor(c.id) }} aria-hidden />
          <div className="grid min-w-0 gap-1">
            <h2 className="text-xl font-semibold tracking-tight break-words">{c.title}</h2>
            <p className="text-sm text-muted-foreground">{c.label}</p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" onClick={() => setEditing(true)} data-testid="timemachine-chapter-edit">
            <Pencil aria-hidden /> Edit
          </Button>
          {timeMachinePageBuilt("evolution") && (
            <Button asChild variant="outline">
              <Link href={`/time-machine/evolution?periods=${encodeURIComponent(`${c.period},now`)}`}>
                <GitCompareArrows aria-hidden /> Compare with now
              </Link>
            </Button>
          )}
          <VisualizerForButton kind="chapter" id={c.id} name={c.title} />
          <Button variant="ghost" onClick={() => setDeleting(true)}>
            <Trash2 aria-hidden /> Delete
          </Button>
        </div>
      </header>
      {c.image && (
        // eslint-disable-next-line @next/next/no-img-element -- the person's own image, served by Sonara only to them
        <img src={imageSrc(c.image)} alt={`Image you added to “${c.title}”`} width={c.image.width} height={c.image.height} className="h-auto max-h-80 w-auto max-w-full justify-self-start rounded-2xl border object-contain" />
      )}
      {c.description && <p className="max-w-prose break-words whitespace-pre-wrap">{c.description}</p>}
      {c.notes && (
        <div className="grid gap-1 rounded-xl border-l-4 border-l-brand bg-muted/40 px-4 py-3">
          <p className="text-xs font-medium text-muted-foreground">Your notes (only you can see them)</p>
          <p className="text-sm break-words whitespace-pre-wrap">{c.notes}</p>
        </div>
      )}
      {c.tags.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Tags">
          {c.tags.map((t) => (
            <li key={t} className="rounded-full border px-2.5 py-0.5 text-xs text-muted-foreground">
              {t}
            </li>
          ))}
        </ul>
      )}
      {(c.refs?.length ?? 0) > 0 && (
        <section aria-labelledby="timemachine-chapter-refs" className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4">
          <h3 id="timemachine-chapter-refs" className="text-base font-semibold tracking-tight">
            What it refers to
          </h3>
          <ReferencesView refs={c.refs ?? []} contextId={`chapter-refs:${c.id}`} name={c.title} />
        </section>
      )}
      <section aria-labelledby="timemachine-chapter-numbers" className="grid gap-3">
        <h3 id="timemachine-chapter-numbers" className="text-base font-semibold tracking-tight">
          What you played then
        </h3>
        <ChapterStatistics period={c.period} name={c.title} id={c.id} />
      </section>
      <PeriodSoundtrack period={c.period} name={c.title} mixId={soundtrack} onMixId={setSoundtrack} />
      <RecommendationsPanel period={c.period} name={c.title} />
      <LinkedMemories refKind="chapter" refId={c.id} />
      {editing && <ChapterFormDialog open={editing} onOpenChange={setEditing} chapter={c} />}
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={`Delete “${c.title}”?`}
        description="The chapter, its notes and its image are deleted. Memories that refer to it keep its name. This can’t be undone."
        confirmLabel="Delete"
        destructive
        onConfirm={() => remove.mutateAsync()}
      />
    </div>
  );
}

"use client";

/**
 * Sonara Time Machine (Phase 41), W3: one listening era (`/time-machine/eras/[id]`): its name, days and status, what it
 * rests on, its statistics and most played recordings, a soundtrack made on request (kept in the address as
 * `?soundtrack=<id>`), nostalgia recommendations in five modes, the memories that refer to it, and Share. Another
 * person's era answers 404 and reads as not found.
 */
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Check, Eye, EyeOff, GitCompareArrows, MoreHorizontal, Pencil, Scissors, SearchX, Trash2 } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { dropdownKit } from "@/components/library/menu-kit";
import { ShareButton } from "@/components/timemachine/sharing/share-dialog";
import { LinkedMemories } from "@/components/timemachine/story/linked-memories";
import { PeriodSoundtrack } from "@/components/timemachine/story/period-soundtrack";
import { PeriodStats } from "@/components/timemachine/story/period-stats";
import { RecommendationsPanel } from "@/components/timemachine/story/recommendations-panel";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useVisualizerFor } from "@/components/visualizer/neighbors/visualizer-for";
import { isApiError } from "@/lib/api/errors";
import { disabledReason, retryUnlessDisabled } from "@/lib/timemachine/api";
import { ERA_STATUS_LABELS, eraKeys, erasApi, eraSpan, localToday } from "@/lib/timemachine/eras";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import { TimeMachineOff } from "../time-machine-shell";
import { EraFormDialog, SplitEraDialog, useEraActions } from "./era-dialogs";
import { EraEvidence } from "./era-evidence";

function BackLink() {
  return (
    <Button asChild variant="ghost" size="sm" className="justify-self-start">
      <Link href="/time-machine/eras">
        <ArrowLeft aria-hidden /> Listening eras
      </Link>
    </Button>
  );
}

/** The `?soundtrack=` of the address, and a setter that keeps the rest. */
export function useSoundtrackParam(): [string | null, (id: string | null) => void] {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const value = params.get("soundtrack");
  const set = (id: string | null) => {
    const next = new URLSearchParams(params.toString());
    if (id) next.set("soundtrack", id);
    else next.delete("soundtrack");
    const query = next.toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  };
  return [value && /^[0-9a-f-]{36}$/i.test(value) ? value : null, set];
}

export function EraDetail({ id }: { id: string }) {
  const router = useRouter();
  const era = useQuery({ queryKey: eraKeys.detail(id), queryFn: () => erasApi.get(id), retry: retryUnlessDisabled });
  const { update, remove } = useEraActions();
  const [soundtrack, setSoundtrack] = useSoundtrackParam();
  const [editing, setEditing] = useState(false);
  const [splitting, setSplitting] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const viz = useVisualizerFor("era", era.data?.id, era.data?.title ?? "");
  if (era.isPending) {
    return (
      <div className="grid gap-4">
        <BackLink />
        <ListSkeleton rows={4} />
      </div>
    );
  }
  if (era.isError) {
    const reason = disabledReason(era.error);
    if (reason) return <TimeMachineOff reason={reason} />;
    return (
      <div className="grid gap-4">
        <BackLink />
        {isApiError(era.error) && era.error.status === 404 ? (
          <EmptyState icon={SearchX} title="This era isn’t there" description="It may have been deleted, merged into another era, or replaced by a new analysis." />
        ) : (
          <ErrorState error={era.error} title="Couldn’t load this era" onRetry={() => void era.refetch()} />
        )}
      </div>
    );
  }
  const e = era.data;
  const today = localToday();
  return (
    <div className="grid min-w-0 gap-6" data-testid="timemachine-era">
      <BackLink />
      <header className="grid gap-2">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="grid min-w-0 gap-1">
            <h2 className="text-xl font-semibold tracking-tight break-words">{e.title}</h2>
            <p className="text-sm text-muted-foreground">{eraSpan(e)}</p>
            <div className="flex flex-wrap gap-2">
              <ToneBadge tone={e.status === "accepted" ? "good" : "neutral"}>{ERA_STATUS_LABELS[e.status]}</ToneBadge>
              <ToneBadge tone="neutral">{e.origin === "user" ? "Named by you" : "Found by Sonara"}</ToneBadge>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {e.status === "proposed" && (
              <Button onClick={() => update.mutate({ id: e.id, changes: { status: "accepted" } })} disabled={update.isPending} data-testid="timemachine-era-keep">
                <Check aria-hidden /> Keep
              </Button>
            )}
            <ShareButton subject={{ kind: "era", id: e.id }} name={e.title} />
            {timeMachinePageBuilt("evolution") && (
              <Button asChild variant="outline">
                <Link href={`/time-machine/evolution?periods=${encodeURIComponent(`${e.spec},now`)}`}>
                  <GitCompareArrows aria-hidden /> Compare with now
                </Link>
              </Button>
            )}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" size="icon" aria-label={`More for ${e.title}`}>
                  <MoreHorizontal aria-hidden />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem onSelect={() => setEditing(true)}>
                  <Pencil aria-hidden /> Edit
                </DropdownMenuItem>
                <DropdownMenuItem onSelect={() => setSplitting(true)} disabled={e.start_day === e.end_day}>
                  <Scissors aria-hidden /> Split
                </DropdownMenuItem>
                {viz.menuItem(dropdownKit)}
                {e.status === "hidden" ? (
                  <DropdownMenuItem onSelect={() => update.mutate({ id: e.id, changes: { status: "accepted" } })}>
                    <Eye aria-hidden /> Show again
                  </DropdownMenuItem>
                ) : (
                  <DropdownMenuItem onSelect={() => update.mutate({ id: e.id, changes: { status: "hidden" } })}>
                    <EyeOff aria-hidden /> Hide
                  </DropdownMenuItem>
                )}
                <DropdownMenuSeparator />
                <DropdownMenuItem variant="destructive" onSelect={() => setDeleting(true)}>
                  <Trash2 aria-hidden /> Delete
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>
        {e.description && (
          <div className="grid gap-1 rounded-xl border-l-4 border-l-brand bg-muted/40 px-4 py-3">
            <p className="text-xs font-medium text-muted-foreground">Your description</p>
            <p className="text-sm whitespace-pre-wrap break-words">{e.description}</p>
          </div>
        )}
      </header>
      <section aria-labelledby="timemachine-era-why" className="grid gap-3">
        <h3 id="timemachine-era-why" className="text-base font-semibold tracking-tight">
          What it rests on
        </h3>
        <EraEvidence era={e} />
      </section>
      <section aria-labelledby="timemachine-era-numbers" className="grid gap-3">
        <h3 id="timemachine-era-numbers" className="text-base font-semibold tracking-tight">
          In numbers
        </h3>
        <PeriodStats statistics={e.statistics} name={e.title} contextId={`era:${e.id}`} />
      </section>
      <PeriodSoundtrack period={e.spec} name={e.title} mixId={soundtrack} onMixId={setSoundtrack} />
      <RecommendationsPanel period={e.spec} name={e.title} />
      <LinkedMemories refKind="era" refId={e.id} />
      {viz.dialog}
      {editing && <EraFormDialog open={editing} onOpenChange={setEditing} era={e} today={today} />}
      {splitting && <SplitEraDialog era={e} open={splitting} onOpenChange={setSplitting} />}
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={`Delete “${e.title}”?`}
        description={e.origin === "detected" ? "A later analysis may propose it again. To keep it away, hide it instead." : "The era you named is deleted. Memories that refer to it keep its name."}
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          await remove.mutateAsync(e);
          router.push("/time-machine/eras");
        }}
      />
    </div>
  );
}

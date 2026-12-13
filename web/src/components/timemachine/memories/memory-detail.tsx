"use client";

/**
 * Sonara Time Machine (Phase 41), W3: one memory (`/time-machine/memories/[id]`): the person's own words ("Written by
 * you"), its date, reminder, image and tags, and what it refers to (recordings play). Edit, Share, Export as JSON and
 * Delete. Another person's memory answers 404 and reads as not found.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, BellRing, Download, Pencil, SearchX, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { ShareButton } from "@/components/timemachine/sharing/share-dialog";
import { ReferencesView } from "@/components/timemachine/story/references";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { disabledReason, retryUnlessDisabled, timeMachineKeys } from "@/lib/timemachine/api";
import { formatDay, formatInstantDay } from "@/lib/timemachine/format";
import { imageSrc } from "@/lib/timemachine/images";
import { downloadText, memoriesApi, memoryExport, memoryKeys, memoryTitle } from "@/lib/timemachine/memories";
import { TimeMachineOff } from "../time-machine-shell";
import { MemoryFormDialog } from "./memory-form";

function BackLink() {
  return (
    <Button asChild variant="ghost" size="sm" className="justify-self-start">
      <Link href="/time-machine/memories">
        <ArrowLeft aria-hidden /> Memories
      </Link>
    </Button>
  );
}

export function MemoryDetail({ id }: { id: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const memory = useQuery({ queryKey: memoryKeys.detail(id), queryFn: () => memoriesApi.get(id), retry: (n, e) => !(isApiError(e) && e.status === 404) && retryUnlessDisabled(n, e) });
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const remove = useMutation({
    mutationFn: () => memoriesApi.remove(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: memoryKeys.all });
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.overview });
      toast.success("Memory deleted");
      router.push("/time-machine/memories");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t delete the memory.")),
  });
  if (memory.isPending) {
    return (
      <div className="grid gap-4">
        <BackLink />
        <ListSkeleton rows={3} />
      </div>
    );
  }
  if (memory.isError) {
    const reason = disabledReason(memory.error);
    if (reason) return <TimeMachineOff reason={reason} />;
    return (
      <div className="grid gap-4">
        <BackLink />
        {isApiError(memory.error) && memory.error.status === 404 ? (
          <EmptyState icon={SearchX} title="This memory isn’t there" description="It may have been deleted." />
        ) : (
          <ErrorState error={memory.error} title="Couldn’t load this memory" onRetry={() => void memory.refetch()} />
        )}
      </div>
    );
  }
  const m = memory.data;
  const title = memoryTitle(m);
  return (
    <article className="grid min-w-0 gap-5" aria-labelledby="timemachine-memory-title" data-testid="timemachine-memory">
      <BackLink />
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid min-w-0 gap-1">
          <h2 id="timemachine-memory-title" className="text-xl font-semibold tracking-tight break-words">
            {title}
          </h2>
          <p className="text-sm text-muted-foreground">{["Written by you", m.date?.label].filter(Boolean).join(" · ")}</p>
          {m.remind_on && (
            <p className="inline-flex items-center gap-1.5 text-sm text-muted-foreground">
              <BellRing className="size-4" aria-hidden /> Reminder on {formatDay(m.remind_on, "long")}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" onClick={() => setEditing(true)} data-testid="timemachine-memory-edit">
            <Pencil aria-hidden /> Edit
          </Button>
          <ShareButton subject={{ kind: "memory", id: m.id }} name={title} />
          <Button
            variant="outline"
            onClick={() => {
              const file = memoryExport(m);
              downloadText(file.fileName, file.json);
            }}
          >
            <Download aria-hidden /> Export
          </Button>
          <Button variant="ghost" onClick={() => setDeleting(true)} data-testid="timemachine-memory-delete">
            <Trash2 aria-hidden /> Delete
          </Button>
        </div>
      </header>
      {m.image && (
        // eslint-disable-next-line @next/next/no-img-element -- the person's own image, served by Sonara only to them
        <img src={imageSrc(m.image)} alt={`Image you added to “${title}”`} width={m.image.width} height={m.image.height} className="h-auto max-h-[28rem] w-auto max-w-full justify-self-start rounded-2xl border object-contain" data-testid="timemachine-memory-image" />
      )}
      {m.note && <p className="max-w-prose text-base break-words whitespace-pre-wrap">{m.note}</p>}
      {m.tags.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Tags">
          {m.tags.map((t) => (
            <li key={t}>
              <Link href={`/time-machine/memories?tag=${encodeURIComponent(t)}`} className="inline-flex min-h-6 items-center rounded-full border px-2.5 text-xs text-muted-foreground outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">
                {t}
              </Link>
            </li>
          ))}
        </ul>
      )}
      {(m.refs?.length ?? 0) > 0 && (
        <section aria-labelledby="timemachine-memory-refs" className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4">
          <h3 id="timemachine-memory-refs" className="text-base font-semibold tracking-tight">
            What it refers to
          </h3>
          <ReferencesView refs={m.refs ?? []} contextId={`memory:${m.id}`} name={title} />
        </section>
      )}
      <p className="text-xs text-muted-foreground">
        Written on {formatInstantDay(m.created_at, "long")}
        {m.updated_at !== m.created_at ? `, last changed on ${formatInstantDay(m.updated_at, "long")}` : ""}.
      </p>
      {editing && <MemoryFormDialog open={editing} onOpenChange={setEditing} memory={m} />}
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={`Delete “${title}”?`}
        description="The memory, its image and its references are deleted, and anything you shared of it stops being shared. This can’t be undone."
        confirmLabel="Delete"
        destructive
        onConfirm={() => remove.mutateAsync()}
      />
    </article>
  );
}

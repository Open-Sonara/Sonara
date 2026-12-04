"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, ArchiveRestore, Download, ListX, Pause, Pencil, Play, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import { ACCESS_LABELS, canEditCollection, canManageCollection, completionText, countsText, kindLabel, SCOPE_LABELS, STATE_LABELS } from "@/lib/collections/labels";
import type { Collection } from "@/lib/collections/types";
import { CollectionFormDialog } from "./collection-form-dialog";
import { CompletionPreviewDialog } from "./completion-preview-dialog";

export const DELETE_PROMISE = "Deleting removes the collection’s definition only. Your recordings, playlists, favorites and listening history stay as they are.";

function Facts({ collection }: { collection: Collection }) {
  const rows: [string, string][] = [
    ["Kind", kindLabel(collection.kind)],
    ["Visibility", SCOPE_LABELS[collection.scope]],
    ["Owner", collection.owner_name ?? "Everyone on this server"],
    ["Your access", ACCESS_LABELS[collection.access]],
    ["State", STATE_LABELS[collection.state]],
    ["Completion", completionText(collection.stats)],
    ["Recordings", countsText(collection.stats)],
  ];
  return (
    <dl className="grid gap-x-6 gap-y-2 rounded-2xl border bg-card p-4 text-sm sm:grid-cols-[max-content_1fr]" data-testid="collection-facts">
      {rows.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-muted-foreground">{label}</dt>
          <dd data-testid={`collection-fact-${label.toLowerCase().replace(/\s+/g, "-")}`}>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** `/collections/[id]`: a collection's definition and the actions on it (edit, pause, archive, delete). */
export function CollectionDetail({ id }: { id: UUID }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [previewing, setPreviewing] = useState(false); // Phase 35 (B3)
  const detail = useQuery({ queryKey: collectionKeys.detail(id), queryFn: () => collectionsApi.get(id) });
  const act = useMutation({
    mutationFn: (action: "pause" | "resume" | "archive" | "restore") => collectionsApi[action](id),
    onSuccess: (saved, action) => {
      queryClient.setQueryData(collectionKeys.detail(id), saved);
      void queryClient.invalidateQueries({ queryKey: collectionKeys.lists });
      toast.success({ pause: "Collection paused", resume: "Collection resumed", archive: "Collection archived", restore: "Collection restored" }[action]);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the collection.")),
  });

  if (detail.isPending) return <ListSkeleton rows={3} />;
  if (detail.isError) return <ErrorState error={detail.error} title="Couldn’t load the collection" onRetry={() => void detail.refetch()} />;
  const collection = detail.data;
  const manage = canManageCollection(collection.access);
  const edit = canEditCollection(collection.access);
  const archived = collection.state === "archived";

  const remove = async () => {
    try {
      await collectionsApi.remove(id);
    } catch (e) {
      toast.error(errorMessage(e, "Couldn’t delete the collection."));
      throw e;
    }
    queryClient.removeQueries({ queryKey: collectionKeys.detail(id) });
    void queryClient.invalidateQueries({ queryKey: collectionKeys.lists });
    toast.success(`Deleted “${collection.name}”. No music was removed.`);
    router.push("/collections/mine");
  };

  return (
    <article className="grid min-w-0 gap-4" data-testid="collection-detail">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid min-w-0 gap-1">
          <p className="text-sm">
            <Link href="/collections/mine" className="text-muted-foreground underline underline-offset-4">
              My collections
            </Link>
          </p>
          <h2 className="text-xl font-semibold text-balance" data-testid="collection-title">
            {collection.name}
          </h2>
          <div className="flex flex-wrap gap-2">
            {collection.state !== "active" && <ToneBadge tone={collection.state === "paused" ? "warning" : "neutral"}>{STATE_LABELS[collection.state]}</ToneBadge>}
            {collection.needs_review && <ToneBadge tone="warning">Needs review</ToneBadge>}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {/* Phase 35 (B3): the collection's missing recordings and completing it */}
          <Button variant="outline" asChild>
            <Link href={`/collections/missing?collection=${collection.id}`} data-testid="collection-missing">
              <ListX aria-hidden /> Missing recordings
            </Link>
          </Button>
          {manage && !archived && (
            <Button variant="outline" onClick={() => setPreviewing(true)} data-testid="collection-preview">
              <Download aria-hidden /> Preview completion
            </Button>
          )}
          {edit && !archived && (
            <Button variant="outline" onClick={() => setEditing(true)} data-testid="collection-edit">
              <Pencil aria-hidden /> Edit
            </Button>
          )}
          {manage && collection.state === "active" && (
            <Button variant="outline" onClick={() => act.mutate("pause")} disabled={act.isPending} data-testid="collection-pause">
              <Pause aria-hidden /> Pause
            </Button>
          )}
          {manage && collection.state === "paused" && (
            <Button variant="outline" onClick={() => act.mutate("resume")} disabled={act.isPending} data-testid="collection-resume">
              <Play aria-hidden /> Resume
            </Button>
          )}
          {manage && !archived && (
            <Button variant="outline" onClick={() => act.mutate("archive")} disabled={act.isPending} data-testid="collection-archive">
              <Archive aria-hidden /> Archive
            </Button>
          )}
          {manage && archived && (
            <Button variant="outline" onClick={() => act.mutate("restore")} disabled={act.isPending} data-testid="collection-restore">
              <ArchiveRestore aria-hidden /> Restore
            </Button>
          )}
          {manage && (
            <Button variant="outline" onClick={() => setDeleting(true)} data-testid="collection-delete">
              <Trash2 aria-hidden /> Delete
            </Button>
          )}
        </div>
      </div>
      {collection.description && <p className="max-w-3xl text-sm text-pretty whitespace-pre-line">{collection.description}</p>}
      {archived && <p className="text-sm text-muted-foreground">Archived: nothing is monitored or acquired for it. Restore it to change it again.</p>}
      <Facts collection={collection} />
      <CollectionFormDialog open={editing} onOpenChange={setEditing} collection={collection} />
      {manage && !archived && <CompletionPreviewDialog open={previewing} onOpenChange={setPreviewing} collection={collection} />}
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={`Delete “${collection.name}”?`}
        description={DELETE_PROMISE}
        confirmLabel="Delete collection"
        destructive
        onConfirm={remove}
      />
    </article>
  );
}

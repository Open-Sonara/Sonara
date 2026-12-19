"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { AlertTriangle, Check, Search } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { useFocusReturn } from "@/components/ui/use-focus-return";
import { albumsApi, artistsApi, searchApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { cn } from "@/lib/utils";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { useRefreshCatalog } from "./use-metadata-actions";

export type MergeKind = "album" | "artist";

export interface MergeCandidate {
  id: string;
  name: string;
  detail: string;
  artwork: string | null;
}

function useCandidates(kind: MergeKind, query: string, excludeId: string) {
  const q = useDebouncedValue(query.trim(), 250);
  return useQuery({
    queryKey: ["search", "merge", kind, q],
    queryFn: ({ signal }) => searchApi.search(q, 20, signal),
    enabled: q.length >= 1,
    select: (data): MergeCandidate[] =>
      kind === "album"
        ? data.albums
            .filter((a) => a.id !== excludeId)
            .map((a) => ({
              id: a.id,
              name: a.title,
              detail: [a.artist?.name ?? (a.compilation ? "Various artists" : "Unknown artist"), a.year, `${a.track_count} track${a.track_count === 1 ? "" : "s"}`].filter(Boolean).join(" · "),
              artwork: a.artwork_url,
            }))
        : data.artists
            .filter((a) => a.id !== excludeId)
            .map((a) => ({ id: a.id, name: a.name, detail: `${a.album_count} album${a.album_count === 1 ? "" : "s"} · ${a.track_count} track${a.track_count === 1 ? "" : "s"}`, artwork: a.artwork_url })),
  });
}

function usePreset(kind: MergeKind, id: string | null | undefined) {
  return useQuery({
    queryKey: ["merge-preset", kind, id],
    queryFn: async (): Promise<MergeCandidate> => {
      if (kind === "album") {
        const a = await albumsApi.get(id!);
        return { id: a.id, name: a.title, detail: [a.artist?.name, a.year].filter(Boolean).join(" · "), artwork: a.artwork_url };
      }
      const a = await artistsApi.get(id!);
      return { id: a.id, name: a.name, detail: `${a.album_count} albums · ${a.track_count} tracks`, artwork: a.artwork_url };
    },
    enabled: Boolean(id),
  });
}

/**
 * Merge two albums or artists. Merges move tracks, favorites and aliases and
 * cannot be undone, so the dialog says so before the button.
 */
export function MergeDialog({
  kind,
  current,
  open,
  onOpenChange,
  conflictTargetId,
  suggested,
  onMerged,
}: {
  kind: MergeKind;
  current: { id: string; name: string };
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** From a rename conflict: merge the current one into this existing one. */
  conflictTargetId?: string | null;
  /** Phase 43: those that may be the same one, to choose from without searching. One alone is chosen already. */
  suggested?: MergeCandidate[];
  /** Phase 43: what happens afterwards, instead of going to the one that was kept. */
  onMerged?: () => void;
}) {
  const router = useRouter();
  const refresh = useRefreshCatalog();
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState<MergeCandidate | null>(suggested?.length === 1 ? suggested[0] : null);
  const [keep, setKeep] = useState<"current" | "other">(conflictTargetId ? "other" : "current");
  const [error, setError] = useState<string | null>(null);
  const candidates = useCandidates(kind, query, current.id);
  const preset = usePreset(kind, conflictTargetId);
  const other = conflictTargetId ? (preset.data ?? null) : picked;
  const noun = kind === "album" ? "album" : "artist";
  const searching = query.trim() !== "";
  const targetId = keep === "current" ? current.id : other?.id;
  const sourceId = keep === "current" ? other?.id : current.id;
  const targetName = keep === "current" ? current.name : other?.name;
  const sourceName = keep === "current" ? other?.name : current.name;

  const merge = useMutation({
    mutationFn: () => (kind === "album" ? albumsApi.merge(targetId!, [sourceId!]) : artistsApi.merge(targetId!, [sourceId!])),
    onSuccess: () => {
      void refresh();
      toast.success(`Merged “${sourceName}” into “${targetName}”`);
      onOpenChange(false);
      if (onMerged) onMerged();
      else router.push(kind === "album" ? `/albums/${targetId}` : `/artists/${targetId}`);
    },
    onError: (err) => setError(errorMessage(err, "Couldn’t merge them.")),
  });

  const option = (c: MergeCandidate) => (
    <li key={c.id}>
      <button
        type="button"
        onClick={() => setPicked(c)}
        aria-pressed={picked?.id === c.id}
        className={cn(
          "flex w-full min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 text-left outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring",
          picked?.id === c.id && "bg-brand/10",
        )}
      >
        <Artwork src={c.artwork} size={64} className="size-9 shrink-0" rounded={kind === "artist" ? "rounded-full" : "rounded-md"} sizes="36px" />
        <span className="grid min-w-0 flex-1">
          <span className="truncate text-sm font-medium">{c.name}</span>
          <span className="truncate text-xs text-muted-foreground">{c.detail}</span>
        </span>
        {picked?.id === c.id && <Check className="size-4 shrink-0 text-brand" aria-hidden />}
      </button>
    </li>
  );
  const focus = useFocusReturn();

  return (
    <Dialog open={open} onOpenChange={(next) => !merge.isPending && onOpenChange(next)}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-xl" data-testid="merge-dialog" {...focus}>
        <DialogHeader>
          <DialogTitle>{conflictTargetId ? `Merge into the existing ${noun}?` : `Merge ${noun}s`}</DialogTitle>
          <DialogDescription>
            {conflictTargetId
              ? `Another ${noun} already has that name. Merging moves everything from “${current.name}” into it.`
              : `Combine “${current.name}” with another ${noun} that is really the same one.`}
          </DialogDescription>
        </DialogHeader>
        <FormAlert>{error}</FormAlert>

        {!conflictTargetId && (
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="merge-search">Find the other {noun}</Label>
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
              <Input id="merge-search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={`Search ${noun}s`} className="pl-8" autoFocus={!suggested?.length} />
            </div>
            {(searching || Boolean(suggested?.length)) && (
              <ul className="grid max-h-60 gap-1 overflow-y-auto rounded-xl border p-1" aria-label={searching ? `Matching ${noun}s` : `${kind === "album" ? "Albums" : "Artists"} that may be the same`}>
                {!searching ? (
                  suggested!.map(option)
                ) : candidates.isPending ? (
                  <li className="px-2 py-2 text-sm text-muted-foreground">Searching…</li>
                ) : candidates.isError ? (
                  <li className="px-2 py-2 text-sm text-destructive">{errorMessage(candidates.error, "Search failed.")}</li>
                ) : candidates.data.length === 0 ? (
                  <li className="px-2 py-2 text-sm text-muted-foreground">No other {noun}s match.</li>
                ) : (
                  candidates.data.map(option)
                )}
              </ul>
            )}
          </div>
        )}

        {other && !conflictTargetId && (
          <fieldset className="grid gap-2">
            <legend className="pb-1 text-sm font-medium">Which one to keep</legend>
            <RadioGroup value={keep} onValueChange={(v) => setKeep(v as "current" | "other")} className="grid gap-2">
              {(
                [
                  ["current", current.name],
                  ["other", other.name],
                ] as const
              ).map(([value, name]) => (
                <Label key={value} htmlFor={`keep-${value}`} className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5">
                  <RadioGroupItem id={`keep-${value}`} value={value} className="mt-0.5" />
                  <span className="grid min-w-0 gap-0.5">
                    <span className="break-words text-sm font-medium">Keep “{name}”</span>
                    <span className="text-xs text-muted-foreground">{value === "current" ? `The other ${noun} is merged into this one.` : `This ${noun} is merged into it${onMerged ? "" : " and you go there afterwards"}.`}</span>
                  </span>
                </Label>
              ))}
            </RadioGroup>
          </fieldset>
        )}

        {other && (
          <div role="note" className="flex items-start gap-2 rounded-xl border border-destructive/40 bg-destructive/10 p-3 text-sm">
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
            <p>
              <span className="font-medium">This can’t be undone.</span> Tracks, favorites and other names of “{sourceName}” move to “{targetName}”, gaps in “{targetName}”
              are filled from it, and “{sourceName}” disappears. {kind === "artist" && "Albums with the same title are merged too. "}Rescans keep them merged.
            </p>
          </div>
        )}

        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={merge.isPending}>
            Cancel
          </Button>
          <Button type="button" variant="destructive" disabled={!other || merge.isPending} onClick={() => merge.mutate()}>
            {merge.isPending ? "Merging…" : "Merge permanently"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

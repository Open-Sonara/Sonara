"use client";

import { useQuery } from "@tanstack/react-query";
import { Check, Play, Search } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { searchApi } from "@/lib/api/endpoints";
import type { UUID } from "@/lib/api/types";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { ENTITY_LABELS, manualTriggerEntity } from "@/lib/flow/manual";
import type { FlowManualEntity } from "@/lib/flow/types";
import { usePlaylistsIndex } from "@/lib/library/use-playlists";
import { cn } from "@/lib/utils";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { useRunWorkflow } from "./use-run-workflow";

interface Choice {
  id: UUID;
  title: string;
  detail: string | null;
}

/** Search the library (tracks, albums, artists) or your playlists for the item a manual run works on. */
export function EntityPicker({ type, value, onChange }: { type: FlowManualEntity; value: Choice | null; onChange: (choice: Choice) => void }) {
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 250);
  const search = useQuery({
    queryKey: ["search", "flow-run", type, q],
    queryFn: ({ signal }) => searchApi.search(q, 10, signal),
    enabled: type !== "playlist" && q.length >= 2,
    staleTime: 30_000,
  });
  const playlists = usePlaylistsIndex();
  let choices: Choice[] = [];
  if (type === "playlist") {
    const needle = q.toLowerCase();
    choices = (playlists.data?.playlists ?? []).filter((p) => !needle || p.name.toLowerCase().includes(needle)).slice(0, 30).map((p) => ({ id: p.id, title: p.name, detail: null }));
  } else if (search.data) {
    if (type === "track") choices = search.data.tracks.map((t) => ({ id: t.id, title: t.title, detail: t.artists.map((a) => a.name).join(", ") || null }));
    if (type === "album") choices = search.data.albums.map((a) => ({ id: a.id, title: a.title, detail: a.artist?.name ?? null }));
    if (type === "artist") choices = search.data.artists.map((a) => ({ id: a.id, title: a.name, detail: null }));
  }
  const loading = type === "playlist" ? playlists.isPending : search.isFetching && q.length >= 2;
  const label = ENTITY_LABELS[type];
  return (
    <div className="grid gap-2" data-testid="flow-entity-picker">
      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={type === "playlist" ? "Filter your playlists" : `Search for ${label.article}`}
          aria-label={type === "playlist" ? "Filter your playlists" : `Search for ${label.article}`}
          className="pl-8"
          autoFocus
        />
      </div>
      {search.isError && type !== "playlist" ? (
        <ErrorState error={search.error} title="Couldn’t search" />
      ) : loading ? (
        <Skeleton className="h-24" />
      ) : choices.length === 0 ? (
        <p className="px-1 text-sm text-muted-foreground">
          {type === "playlist" ? (q ? "No playlist matches." : "You have no playlists.") : q.length < 2 ? "Type at least two letters." : `No ${label.one} matches.`}
        </p>
      ) : (
        <ul className="scrollbar-thin grid max-h-64 gap-0.5 overflow-y-auto" role="listbox" aria-label={`Choose ${label.article}`}>
          {choices.map((c) => {
            const selected = value?.id === c.id;
            return (
              <li key={c.id} role="option" aria-selected={selected}>
                <button
                  type="button"
                  onClick={() => onChange(c)}
                  className={cn(
                    "flex w-full min-w-0 items-center gap-2 rounded-lg px-2.5 py-2 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring",
                    selected && "bg-accent",
                  )}
                >
                  <span className="grid min-w-0 flex-1">
                    <span className="truncate font-medium">{c.title}</span>
                    {c.detail && <span className="truncate text-xs text-muted-foreground">{c.detail}</span>}
                  </span>
                  {selected && <Check className="size-4 shrink-0 text-brand" aria-hidden />}
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/**
 * "Run" from the workflow list: reads the published version's manual trigger, asks for the item it works on when it
 * needs one, then starts it.
 */
export function RunWorkflowDialog({ workflow, onClose }: { workflow: { id: UUID; name: string }; onClose: () => void }) {
  const detail = useQuery({ queryKey: flowKeys.workflow(workflow.id), queryFn: () => flowApi.get(workflow.id) });
  const run = useRunWorkflow();
  const [choice, setChoice] = useState<Choice | null>(null);
  const entity = detail.data ? manualTriggerEntity(detail.data.published) : undefined;
  const needsItem = entity && entity !== "none" ? entity : null;
  const start = () => {
    if (!entity) return;
    run.mutate(
      { id: workflow.id, name: workflow.name, body: needsItem && choice ? { entity_type: needsItem, entity_id: choice.id } : {} },
      { onSuccess: onClose },
    );
  };
  return (
    <Dialog open onOpenChange={(open) => !open && !run.isPending && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="flow-run-dialog">
        <DialogHeader>
          <DialogTitle>Run “{workflow.name}”</DialogTitle>
          <DialogDescription>
            {needsItem ? `It works on ${ENTITY_LABELS[needsItem].article}: choose one.` : "Runs the published version now, as its owner."}
          </DialogDescription>
        </DialogHeader>
        {detail.isPending ? (
          <Skeleton className="h-24" />
        ) : detail.isError ? (
          <ErrorState error={detail.error} title="Couldn’t load the workflow" onRetry={() => void detail.refetch()} />
        ) : entity === null ? (
          <p className="text-sm text-muted-foreground" data-testid="flow-run-no-manual">
            Its published version has no manual trigger, so it only runs when its trigger fires. To start it from here, add a manual trigger in the editor and publish.
          </p>
        ) : needsItem ? (
          <EntityPicker type={needsItem} value={choice} onChange={setChoice} />
        ) : null}
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={run.isPending}>
            Cancel
          </Button>
          {entity !== null && (
            <Button onClick={start} disabled={!entity || run.isPending || (needsItem !== null && !choice)}>
              <Play aria-hidden /> {run.isPending ? "Starting…" : "Run now"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

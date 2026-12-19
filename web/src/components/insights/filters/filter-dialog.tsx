"use client";

/**
 * Sonara Insights (Phase 43, 58.37): the filter editor in a dialog, with the filters somebody saved for the same data.
 *
 *     <FilterDialog dataset={view.dataset} value={view.filter} onApply={view.setFilter} onClose={close} />
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Bookmark, Pencil, Trash2 } from "lucide-react";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { insightsApi, retryInsights } from "@/lib/insights/api";
import { nodeText } from "@/lib/insights/filters";
import { insightsKeys } from "@/lib/insights/keys";
import type { DatasetInfo, FilterNode, SavedFilter } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { rememberNames } from "@/lib/insights/w4/names";
import { FilterEditor, useFilterDraft } from "./filter-editor";

const NAME_MAX = 120;

export function useSavedFilters(dataset: string, enabled = true) {
  return useQuery({ queryKey: [...insightsKeys.filters, dataset], queryFn: () => insightsApi.filters(dataset), staleTime: 60_000, retry: retryInsights, enabled });
}

export function FilterDialog({
  dataset,
  value,
  onApply,
  onClose,
  title = "Filter",
  description,
  canSave: savable = true,
  tooLong = "This filter is too long for the page’s address. Leave something out.",
}: {
  dataset: DatasetInfo;
  value: FilterNode | null;
  /** false: it can't be used (`tooLong` says why); then the dialog stays. */
  onApply: (filter: FilterNode | null) => boolean | void;
  onClose: () => void;
  title?: string;
  description?: string;
  /** False where a filter is about several kinds of data at once: those can't be saved under one. */
  canSave?: boolean;
  tooLong?: string;
}) {
  const queryClient = useQueryClient();
  const draft = useFilterDraft(value, dataset.fields);
  const canSave = (useInsightsStatus().data?.can_create ?? false) && savable;
  const saved = useSavedFilters(dataset.key, savable);
  const [view, setView] = useState<"edit" | "saved">("edit");
  /** The saved filter this one began as. */
  const [from, setFrom] = useState<SavedFilter | null>(null);
  const [naming, setNaming] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const count = saved.data?.items.length ?? 0;

  const switchTo = (next: "edit" | "saved") => {
    setView(next);
    requestAnimationFrame(() => heading.current?.focus());
  };
  const apply = () => {
    setProblem(null);
    if (!draft.check()) return;
    if (onApply(draft.filter) === false) setProblem(tooLong);
    else onClose();
  };
  const update = useMutation({
    mutationFn: (filter: FilterNode) => insightsApi.updateFilter(from!.id, { filters: filter }),
    onSuccess: (next) => {
      void queryClient.invalidateQueries({ queryKey: insightsKeys.filters });
      setFrom(next);
      draft.reset(next.filters);
      toast.success(`Saved “${next.name}”`);
    },
    onError: (error) => setProblem(draft.refuse(error)[0] ?? errorMessage(error, "Couldn’t save it.")),
  });

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="grid max-h-[min(100dvh-2rem,48rem)] grid-rows-[auto_minmax(0,1fr)_auto] sm:max-w-2xl" data-testid="filter-dialog">
        <DialogHeader>
          <DialogTitle ref={heading} tabIndex={-1} className="outline-none">
            {view === "saved" ? "Saved filters" : title}
          </DialogTitle>
          <DialogDescription>{view === "saved" ? `Filters you saved for “${dataset.label}”.` : (description ?? (dataset.key ? `What counts in “${dataset.label}”.` : `What counts on ${dataset.label}.`))}</DialogDescription>
        </DialogHeader>
        <div className="-mx-4 min-h-0 overflow-y-auto overscroll-contain px-4 py-1">
          {view === "saved" ? (
            <SavedList
              dataset={dataset}
              saved={saved}
              canChange={canSave}
              onUse={(filter) => {
                rememberNames(filter.labels);
                setFrom(filter);
                draft.reset(filter.filters);
                switchTo("edit");
              }}
              onRemoved={(id) => from?.id === id && setFrom(null)}
            />
          ) : (
            <div className="grid gap-4">
              <FilterEditor dataset={dataset} draft={draft} />
              {canSave && draft.filter && !naming && (
                <div className="flex flex-wrap gap-2 border-t pt-3">
                  {from && draft.changed && (
                    <Button type="button" variant="outline" size="sm" disabled={update.isPending} onClick={() => draft.check() && update.mutate(draft.filter as FilterNode)}>
                      <Bookmark aria-hidden /> Save changes to “{from.name}”
                    </Button>
                  )}
                  <Button type="button" variant="ghost" size="sm" onClick={() => draft.check() && setNaming(true)} data-testid="filter-save">
                    <Bookmark aria-hidden /> {from ? "Save as another filter" : "Save this filter"}
                  </Button>
                </div>
              )}
              {naming && draft.filter && (
                <SaveForm
                  dataset={dataset.key}
                  filter={draft.filter}
                  onClose={() => setNaming(false)}
                  onSaved={(next) => {
                    setNaming(false);
                    setFrom(next);
                    draft.reset(next.filters);
                  }}
                  onRefused={(error) => draft.refuse(error)}
                />
              )}
            </div>
          )}
        </div>
        <DialogFooter className="items-center">
          {problem && (
            <p role="alert" className="mr-auto min-w-0 text-[0.8rem] text-destructive">
              {problem}
            </p>
          )}
          {view === "saved" ? (
            <Button type="button" variant="outline" onClick={() => switchTo("edit")}>
              <ArrowLeft aria-hidden /> Back to the filter
            </Button>
          ) : (
            <>
              {count > 0 && (
                <Button type="button" variant="outline" className="sm:mr-auto" onClick={() => switchTo("saved")} data-testid="filter-saved">
                  <Bookmark aria-hidden /> Saved filters ({count})
                </Button>
              )}
              <Button type="button" variant="outline" onClick={onClose}>
                Cancel
              </Button>
              <Button type="button" onClick={apply} data-testid="filter-apply">
                {draft.filter === null && value !== null ? "Remove the filter" : "Use this filter"}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function SaveForm({ dataset, filter, onClose, onSaved, onRefused }: { dataset: string; filter: FilterNode; onClose: () => void; onSaved: (filter: SavedFilter) => void; onRefused: (error: unknown) => string[] }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () => insightsApi.createFilter({ name: name.trim(), dataset, filters: filter }),
    onSuccess: (next) => {
      void queryClient.invalidateQueries({ queryKey: insightsKeys.filters });
      toast.success(`Saved “${next.name}”`);
      onSaved(next);
    },
    onError: (error) => setProblem(onRefused(error)[0] ?? errorMessage(error, "Couldn’t save it.")),
  });
  return (
    <form
      noValidate
      className="grid gap-3 rounded-lg border p-3"
      onSubmit={(e) => {
        e.preventDefault();
        e.stopPropagation();
        if (!name.trim()) setProblem("Give it a name.");
        else save.mutate();
      }}
    >
      <FormField label="Name of the filter" error={problem}>
        {(c) => <Input {...c} autoFocus maxLength={NAME_MAX} value={name} onChange={(e) => setName(e.target.value)} />}
      </FormField>
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={save.isPending}>
          {save.isPending ? "Saving…" : "Save"}
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={onClose}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function SavedList({
  dataset,
  saved,
  canChange,
  onUse,
  onRemoved,
}: {
  dataset: DatasetInfo;
  saved: ReturnType<typeof useSavedFilters>;
  canChange: boolean;
  onUse: (filter: SavedFilter) => void;
  onRemoved: (id: string) => void;
}) {
  const list = useRef<HTMLUListElement>(null);
  if (saved.isPending)
    return (
      <LoadingRegion label="Loading your filters">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  if (saved.isError) return <ErrorState error={saved.error} title="Couldn’t load your filters" onRetry={() => void saved.refetch()} />;
  if (saved.data.items.length === 0) return <EmptyState icon={Bookmark} title="No saved filters yet" description="Make a filter and save it, and it’s here the next time." />;
  return (
    <ul ref={list} className="grid gap-2" data-testid="saved-filters">
      {saved.data.items.map((f) => (
        <SavedRow
          key={f.id}
          dataset={dataset}
          filter={f}
          canChange={canChange}
          onUse={() => onUse(f)}
          onRemoved={() => {
            onRemoved(f.id);
            // The row is gone, and its button with it.
            requestAnimationFrame(() => list.current?.querySelector<HTMLElement>("button")?.focus());
          }}
        />
      ))}
    </ul>
  );
}

function SavedRow({ dataset, filter, canChange, onUse, onRemoved }: { dataset: DatasetInfo; filter: SavedFilter; canChange: boolean; onUse: () => void; onRemoved: () => void }) {
  const queryClient = useQueryClient();
  const [mode, setMode] = useState<"row" | "rename" | "remove">("row");
  const [name, setName] = useState(filter.name);
  const done = () => void queryClient.invalidateQueries({ queryKey: insightsKeys.filters });
  const rename = useMutation({
    mutationFn: () => insightsApi.updateFilter(filter.id, { name: name.trim() }),
    onSuccess: () => {
      done();
      setMode("row");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t rename it.")),
  });
  const remove = useMutation({
    mutationFn: () => insightsApi.removeFilter(filter.id),
    onSuccess: () => {
      done();
      onRemoved();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete it.")),
  });
  const gone = filter.missing.length;
  return (
    <li className="grid min-w-0 gap-2 rounded-lg border p-3">
      {mode === "rename" ? (
        <form
          className="flex flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            e.stopPropagation();
            if (name.trim()) rename.mutate();
          }}
        >
          <Input autoFocus aria-label="Name of the filter" maxLength={NAME_MAX} value={name} onChange={(e) => setName(e.target.value)} className="min-w-0 flex-1" />
          <Button type="submit" disabled={rename.isPending || !name.trim()}>
            Save
          </Button>
          <Button type="button" variant="ghost" onClick={() => setMode("row")}>
            Cancel
          </Button>
        </form>
      ) : (
        <div className="flex min-w-0 items-start gap-2">
          <div className="grid min-w-0 flex-1 gap-0.5">
            <p className="font-medium break-words" dir="auto">
              {filter.name}
            </p>
            <p className="text-xs text-pretty text-muted-foreground">{nodeText(filter.filters, dataset.fields, filter.labels)}</p>
            {gone > 0 && <p className="text-xs text-muted-foreground">{gone === 1 ? "One thing it names is" : `${gone} things it names are`} no longer in your library.</p>}
          </div>
          <Button type="button" size="sm" variant="outline" onClick={onUse} aria-label={`Use ${filter.name}`}>
            Use
          </Button>
          {canChange && (
            <>
              <Button type="button" size="icon-sm" variant="ghost" aria-label={`Rename ${filter.name}`} onClick={() => setMode("rename")}>
                <Pencil aria-hidden />
              </Button>
              <Button type="button" size="icon-sm" variant="ghost" aria-label={`Delete ${filter.name}`} onClick={() => setMode("remove")}>
                <Trash2 aria-hidden />
              </Button>
            </>
          )}
        </div>
      )}
      {mode === "remove" && (
        <div className="flex flex-wrap items-center gap-2 border-t pt-2" role="group" aria-label={`Delete ${filter.name}?`}>
          <p className="min-w-0 flex-1">Delete this filter? Dashboards and reports keep their own copy.</p>
          <Button type="button" size="sm" variant="destructive" autoFocus disabled={remove.isPending} onClick={() => remove.mutate()}>
            Delete
          </Button>
          <Button type="button" size="sm" variant="ghost" onClick={() => setMode("row")}>
            Keep it
          </Button>
        </div>
      )}
    </li>
  );
}

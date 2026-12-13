"use client";

/**
 * Sonara Time Machine (Phase 41), W3: changing listening eras: name or re-date one (or name a new one), split one in
 * two, merge several, hide, keep and delete. Every change goes through the eras API and refreshes the eras, the
 * periods list (eras are periods) and the overview.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { timeMachineKeys } from "@/lib/timemachine/api";
import { ERA_DESCRIPTION_MAX, ERA_TITLE_MAX, eraDaysError, eraKeys, erasApi, eraSpan, middleDay, splitDayError, type Era, type EraChanges } from "@/lib/timemachine/eras";

/** Refreshes everything that shows eras. */
export function useEraRefresh() {
  const queryClient = useQueryClient();
  return useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: eraKeys.all });
    void queryClient.invalidateQueries({ queryKey: timeMachineKeys.periods });
    void queryClient.invalidateQueries({ queryKey: timeMachineKeys.overview });
  }, [queryClient]);
}

/** Keep, hide or show again, rename or re-date, and delete. */
export function useEraActions() {
  const refresh = useEraRefresh();
  const update = useMutation({
    mutationFn: ({ id, changes }: { id: string; changes: EraChanges }) => erasApi.update(id, changes),
    onSuccess: (era, { changes }) => {
      refresh();
      if (changes.status === "accepted") toast.success(`Kept “${era.title}”`);
      else if (changes.status === "hidden") toast.success(`Hid “${era.title}”. It won’t be proposed again.`);
      else toast.success(`Saved “${era.title}”`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the era.")),
  });
  const remove = useMutation({
    mutationFn: (era: Era) => erasApi.remove(era.id),
    onSuccess: (_, era) => {
      refresh();
      toast.success(`Deleted “${era.title}”`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t delete the era.")),
  });
  return { update, remove };
}

/** The server's message for a field of a refused save, or null. */
export function fieldError(error: unknown, field: string): string | null {
  if (!isApiError(error)) return null;
  return error.fields[field]?.[0] ?? null;
}

export interface EraFormDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The era to change; none to name a new one. */
  era?: Era | null;
  today: string;
  onSaved?: (era: Era) => void;
}

/** Name or re-date an era, or name a new one (`origin: user`, kept). */
export function EraFormDialog({ open, onOpenChange, era, today, onSaved }: EraFormDialogProps) {
  const refresh = useEraRefresh();
  const [title, setTitle] = useState(era?.title ?? "");
  const [description, setDescription] = useState(era?.description ?? "");
  const [start, setStart] = useState(era?.start_day ?? "");
  const [end, setEnd] = useState(era?.end_day ?? "");
  const [tried, setTried] = useState(false);
  const titleError = !title.trim() ? "Give the era a name." : null;
  const daysError = eraDaysError(start, end, today);
  const save = useMutation({
    mutationFn: () => {
      const body = { title: title.trim(), start_day: start, end_day: end, description: description.trim() || null };
      if (!era) return erasApi.create(body);
      const changes: EraChanges = {};
      if (body.title !== era.title) changes.title = body.title;
      if ((body.description ?? null) !== (era.description ?? null)) changes.description = body.description;
      if (start !== era.start_day) changes.start_day = start;
      if (end !== era.end_day) changes.end_day = end;
      return erasApi.update(era.id, changes);
    },
    onSuccess: (saved) => {
      refresh();
      toast.success(era ? `Saved “${saved.title}”` : `Named “${saved.title}”`);
      onSaved?.(saved);
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the era.")),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setTried(true);
    if (titleError || daysError) return;
    save.mutate();
  };
  return (
    <Dialog open={open} onOpenChange={(next) => !save.isPending && onOpenChange(next)}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="timemachine-era-form">
        <form onSubmit={submit} className="grid gap-4" noValidate>
          <DialogHeader>
            <DialogTitle>{era ? "Edit era" : "Name an era"}</DialogTitle>
            <DialogDescription>
              {era ? "Changing its days measures it again over the new days." : "An era of your own, measured over the days you choose. It’s kept as it is: analyses never replace it."}
            </DialogDescription>
          </DialogHeader>
          <FormField label="Name" error={(tried && titleError) || fieldError(save.error, "title")}>
            {(control) => <Input {...control} value={title} maxLength={ERA_TITLE_MAX} onChange={(e) => setTitle(e.target.value)} autoComplete="off" />}
          </FormField>
          <div className="grid gap-3 min-[420px]:grid-cols-2">
            <FormField label="First day" error={fieldError(save.error, "start_day")}>
              {(control) => <Input {...control} type="date" value={start} min="1970-01-01" max={today} onChange={(e) => setStart(e.target.value)} />}
            </FormField>
            <FormField label="Last day" error={fieldError(save.error, "end_day")}>
              {(control) => <Input {...control} type="date" value={end} min={start || "1970-01-01"} max={today} onChange={(e) => setEnd(e.target.value)} />}
            </FormField>
          </div>
          {tried && daysError && (
            <p className="text-[0.8rem] text-destructive" role="alert">
              {daysError}
            </p>
          )}
          <FormField label="Description" optional hint="Your own words. Shares leave it out unless you include it.">
            {(control) => <Textarea {...control} value={description} maxLength={ERA_DESCRIPTION_MAX} rows={3} onChange={(e) => setDescription(e.target.value)} />}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={save.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={save.isPending} data-testid="timemachine-era-save">
              {save.isPending ? "Saving…" : era ? "Save" : "Name era"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Split an era in two at a day (the day starts the second part). */
export function SplitEraDialog({ era, open, onOpenChange }: { era: Era; open: boolean; onOpenChange: (open: boolean) => void }) {
  const refresh = useEraRefresh();
  const [day, setDay] = useState(middleDay(era));
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");
  const error = splitDayError(era, day);
  const split = useMutation({
    mutationFn: () => erasApi.split(era.id, { day, title_before: before.trim() || null, title_after: after.trim() || null }),
    onSuccess: ({ items }) => {
      refresh();
      toast.success(`Split into “${items[0].title}” and “${items[1].title}”`);
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t split the era.")),
  });
  return (
    <Dialog open={open} onOpenChange={(next) => !split.isPending && onOpenChange(next)}>
      <DialogContent className="sm:max-w-lg">
        <form
          className="grid gap-4"
          noValidate
          onSubmit={(e) => {
            e.preventDefault();
            if (!error) split.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle>Split “{era.title}”</DialogTitle>
            <DialogDescription>{eraSpan(era)}. Both parts are kept and measured again. Names you leave empty are made from what each part played most.</DialogDescription>
          </DialogHeader>
          <FormField label="The second part starts on" error={error}>
            {(control) => <Input {...control} type="date" value={day} min={era.start_day} max={era.end_day} onChange={(e) => setDay(e.target.value)} />}
          </FormField>
          <div className="grid gap-3 min-[420px]:grid-cols-2">
            <FormField label="Name of the first part" optional>
              {(control) => <Input {...control} value={before} maxLength={ERA_TITLE_MAX} onChange={(e) => setBefore(e.target.value)} autoComplete="off" />}
            </FormField>
            <FormField label="Name of the second part" optional>
              {(control) => <Input {...control} value={after} maxLength={ERA_TITLE_MAX} onChange={(e) => setAfter(e.target.value)} autoComplete="off" />}
            </FormField>
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={split.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={Boolean(error) || split.isPending}>
              {split.isPending ? "Splitting…" : "Split"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Merge eras into one spanning them all (the earliest keeps its id). */
export function MergeErasDialog({ eras, open, onOpenChange, onMerged }: { eras: Era[]; open: boolean; onOpenChange: (open: boolean) => void; onMerged: () => void }) {
  const refresh = useEraRefresh();
  const [title, setTitle] = useState("");
  const merge = useMutation({
    mutationFn: () => erasApi.merge(eras.map((e) => e.id), title.trim() || null),
    onSuccess: (era) => {
      refresh();
      toast.success(`Merged into “${era.title}”`);
      onMerged();
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t merge the eras.")),
  });
  const first = eras.reduce((a, e) => (e.start_day < a ? e.start_day : a), eras[0]?.start_day ?? "");
  const last = eras.reduce((a, e) => (e.end_day > a ? e.end_day : a), eras[0]?.end_day ?? "");
  return (
    <Dialog open={open} onOpenChange={(next) => !merge.isPending && onOpenChange(next)}>
      <DialogContent className="sm:max-w-lg">
        <form
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            merge.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle>Merge {eras.length} eras</DialogTitle>
            <DialogDescription>One era from {eraSpan({ start_day: first, end_day: last })}, measured again over all those days. The others are deleted.</DialogDescription>
          </DialogHeader>
          <ul className="grid list-disc gap-1 pl-5 text-sm">
            {eras.map((e) => (
              <li key={e.id}>
                {e.title} <span className="text-muted-foreground">({eraSpan(e)})</span>
              </li>
            ))}
          </ul>
          <FormField label="Name" optional hint={`Without one, it keeps “${eras[0]?.title ?? ""}”.`}>
            {(control) => <Input {...control} value={title} maxLength={ERA_TITLE_MAX} onChange={(e) => setTitle(e.target.value)} autoComplete="off" />}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={merge.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={merge.isPending || eras.length < 2}>
              {merge.isPending ? "Merging…" : "Merge"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

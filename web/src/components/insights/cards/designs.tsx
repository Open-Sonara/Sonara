"use client";

/** Sonara Insights (Phase 43, 58.40), W5: one's own card designs: save, rename, use by default, give away as a file, bring one from a file, delete. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileDown, MoreHorizontal, Pencil, Star, Trash2, Upload } from "lucide-react";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { cardsApi } from "@/lib/insights/w5/api";
import { sharingKeys } from "@/lib/insights/w5/keys";
import { saveJson } from "@/lib/insights/w5/save-file";
import type { CardDesign, CardDesignSummary } from "@/lib/insights/w5/types";
import { fileName } from "@/lib/insights/w5/words";
import { useFocusReturn } from "@/components/ui/use-focus-return";
import { DesignSwatch } from "./design-editor";

function NameDialog({ title, description, start, action, pending, error, onSubmit, onClose, instead }: { title: string; description: string; start: string; action: string; pending: boolean; error: unknown; onSubmit: (name: string) => void; onClose: () => void; /** Where focus goes when what opened it is gone. */ instead?: () => HTMLElement | null }) {
  const focus = useFocusReturn(instead);
  const [name, setName] = useState(start);
  const [tried, setTried] = useState(false);
  return (
    <Dialog open onOpenChange={(open) => !open && !pending && onClose()}>
      <DialogContent className="sm:max-w-sm" {...focus}>
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            setTried(true);
            if (name.trim()) onSubmit(name.trim());
          }}
        >
          <DialogHeader>
            <DialogTitle>{title}</DialogTitle>
            <DialogDescription>{description}</DialogDescription>
          </DialogHeader>
          <FormField label="Name" error={tried && !name.trim() ? "Give it a name." : error ? errorMessage(error, "Couldn’t save it.") : null}>
            {(c) => <Input {...c} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} autoComplete="off" />}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={pending}>
              Cancel
            </Button>
            <Button type="submit" disabled={pending}>
              {pending ? "Saving…" : action}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function useDesignsChanged() {
  const queryClient = useQueryClient();
  return () => void queryClient.invalidateQueries({ queryKey: sharingKeys.cardOptions });
}

export function SaveDesignDialog({ design, onClose, onSaved, instead }: { design: CardDesign; onClose: () => void; onSaved: (design: CardDesignSummary) => void; instead?: () => HTMLElement | null }) {
  const changed = useDesignsChanged();
  const save = useMutation({
    mutationFn: (name: string) => cardsApi.saveDesign(name, design),
    onSuccess: (made) => {
      changed();
      toast.success(`Saved “${made.name}”`);
      onSaved(made);
      onClose();
    },
    onError: () => {},
  });
  return <NameDialog title="Save as my design" description="You can use it for every card, and give it to others as a file." start="" action="Save" pending={save.isPending} error={save.error} onSubmit={(name) => save.mutate(name)} onClose={onClose} instead={instead} />;
}

/** "design.colors.text: A text needs…" without the place, which means nothing to a person. */
function importProblem(error: unknown): string {
  const message = errorMessage(error, "Couldn’t read this file.");
  return isApiError(error) && error.status === 422 ? message.replace(/^[a-z_.]+(\[\d+\])?: /, "") : message;
}

const LARGEST = 100_000;

export function MyDesigns() {
  const options = useQuery({ queryKey: sharingKeys.cardOptions, queryFn: cardsApi.options, staleTime: 5 * 60_000 });
  const canMake = useInsightsStatus().data?.can_create === true;
  const changed = useDesignsChanged();
  const file = useRef<HTMLInputElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const [renaming, setRenaming] = useState<CardDesignSummary | null>(null);
  const [removing, setRemoving] = useState<CardDesignSummary | null>(null);
  const failed = (fallback: string) => (error: unknown) => void toast.error(errorMessage(error, fallback));
  const rename = useMutation({ mutationFn: (name: string) => cardsApi.updateDesign(renaming!.ref, { name }), onSuccess: () => { changed(); setRenaming(null); }, onError: () => {} });
  const usual = useMutation({ mutationFn: (design: CardDesignSummary | null) => cardsApi.useByDefault(design?.ref ?? null), onSuccess: (_, design) => { changed(); toast.success(design ? `New cards start with “${design.name}”` : "New cards start with “Ink” again"); }, onError: failed("Couldn’t change your usual design.") });
  const save = useMutation({ mutationFn: (design: CardDesignSummary) => cardsApi.designFile(design.ref), onSuccess: (content, design) => saveJson(content, fileName(design.name, "sonara-card.json")), onError: failed("Couldn’t save the file.") });
  const bring = useMutation({
    mutationFn: async (picked: File) => {
      if (picked.size > LARGEST) throw new Error("This file is too large to be a card design.");
      let content: unknown;
      try {
        content = JSON.parse(await picked.text());
      } catch {
        throw new Error("This isn’t a card design: the file can’t be read.");
      }
      return cardsApi.importDesign(content);
    },
    onSuccess: (made) => {
      changed();
      toast.success(`Added “${made.name}”`);
    },
    onError: (error) => void toast.error(isApiError(error) ? importProblem(error) : error.message),
  });
  if (options.isPending)
    return (
      <LoadingRegion label="Loading your designs">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  if (options.isError) return <ErrorState error={options.error} title="Couldn’t load your designs" onRetry={() => void options.refetch()} />;
  const own = options.data.designs.filter((d) => d.own);
  if (own.length === 0 && !canMake) return null;
  return (
    <section className="grid gap-3" aria-labelledby="my-designs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id="my-designs" ref={heading} tabIndex={-1} className="text-base font-semibold outline-none">
          Your designs
        </h3>
        {canMake && (
          <>
            <input
              ref={file}
              type="file"
              accept=".json,application/json"
              className="sr-only"
              tabIndex={-1}
              aria-label="A card design as a file"
              data-testid="design-file"
              onChange={(e) => {
                const picked = e.target.files?.[0];
                e.target.value = "";
                if (picked) bring.mutate(picked);
              }}
            />
            <Button variant="outline" size="sm" onClick={() => file.current?.click()} disabled={bring.isPending}>
              <Upload aria-hidden /> {bring.isPending ? "Reading…" : "Add from a file"}
            </Button>
          </>
        )}
      </div>
      {own.length === 0 ? (
        <p className="text-sm text-pretty text-muted-foreground">None yet. Change a design’s colors or layout above and save it, or add one somebody gave you as a file.</p>
      ) : (
        <ul className="grid gap-2 sm:grid-cols-2">
          {own.map((d) => (
            <li key={d.ref} className="flex min-w-0 items-center gap-3 rounded-xl border p-2.5" data-testid="my-design">
              <DesignSwatch design={d.design} />
              <span className="grid min-w-0 flex-1">
                <span className="truncate text-sm font-medium" dir="auto">
                  {d.name}
                </span>
                {d.is_default && <span className="text-xs text-muted-foreground">New cards start with it</span>}
              </span>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button variant="ghost" size="icon" aria-label={`More for “${d.name}”`}>
                    <MoreHorizontal aria-hidden />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  {canMake && (
                    <DropdownMenuItem onSelect={() => usual.mutate(d.is_default ? null : d)}>
                      <Star aria-hidden /> {d.is_default ? "Don’t start with it any more" : "Start new cards with it"}
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuItem onSelect={() => save.mutate(d)}>
                    <FileDown aria-hidden /> Save as a file
                  </DropdownMenuItem>
                  {canMake && (
                    <>
                      <DropdownMenuItem onSelect={() => setRenaming(d)}>
                        <Pencil aria-hidden /> Rename
                      </DropdownMenuItem>
                      <DropdownMenuSeparator />
                      <DropdownMenuItem variant="destructive" onSelect={() => setRemoving(d)}>
                        <Trash2 aria-hidden /> Delete
                      </DropdownMenuItem>
                    </>
                  )}
                </DropdownMenuContent>
              </DropdownMenu>
            </li>
          ))}
        </ul>
      )}
      {renaming && <NameDialog key={renaming.ref} title="Rename design" description="Cards you made with it keep their look." start={renaming.name} action="Rename" pending={rename.isPending} error={rename.error} onSubmit={(name) => rename.mutate(name)} onClose={() => { rename.reset(); setRenaming(null); }} />}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => !open && setRemoving(null)}
        title={`Delete “${removing?.name}”?`}
        description="Cards you made with it, and links and embeds that show one, keep their look."
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          try {
            await cardsApi.removeDesign(removing!.ref);
            changed();
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete the design."));
            throw error;
          }
        }}
        onCloseAutoFocus={(e) => {
          e.preventDefault();
          heading.current?.focus();
        }}
      />
    </section>
  );
}

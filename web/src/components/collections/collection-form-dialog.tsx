"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage } from "@/lib/api/errors";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import { CREATABLE_KINDS, KIND_DESCRIPTIONS, kindLabel } from "@/lib/collections/labels";
import type { Collection, CollectionKind } from "@/lib/collections/types";

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Edit this collection; without it the dialog creates one. */
  collection?: Collection | null;
  /** Create a system collection (people with collections.manage). */
  system?: boolean;
  onSaved?: (collection: Collection) => void;
}

export const NAME_MAX = 200;
export const DESCRIPTION_MAX = 5000;

/** Create a collection (name, kind, description) or rename and describe one. */
export function CollectionFormDialog({ open, onOpenChange, collection, system, onSaved }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg" data-testid="collection-form">
        {open && <CollectionForm collection={collection ?? null} system={Boolean(system)} onDone={() => onOpenChange(false)} onSaved={onSaved} />}
      </DialogContent>
    </Dialog>
  );
}

function CollectionForm({ collection, system, onDone, onSaved }: { collection: Collection | null; system: boolean; onDone: () => void; onSaved?: (c: Collection) => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(collection?.name ?? "");
  const [description, setDescription] = useState(collection?.description ?? "");
  const [kind, setKind] = useState<CollectionKind>(collection?.kind ?? CREATABLE_KINDS[0]);
  const [error, setError] = useState<string | null>(null);
  const editing = collection !== null;
  const save = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), description: description.trim() || null };
      return editing ? collectionsApi.update(collection.id, body) : collectionsApi.create({ ...body, kind, scope: system ? "system" : "personal" });
    },
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      queryClient.setQueryData(collectionKeys.detail(saved.id), saved);
      toast.success(editing ? "Collection saved" : `Created “${saved.name}”`);
      onSaved?.(saved);
      onDone();
    },
    onError: (e) => toast.error(errorMessage(e, editing ? "Couldn’t save the collection." : "Couldn’t create the collection.")),
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim()) {
      setError("Enter a name.");
      return;
    }
    setError(null);
    save.mutate();
  };

  return (
    <form onSubmit={submit} className="grid gap-4" noValidate>
      <DialogHeader>
        <DialogTitle>{editing ? "Edit collection" : system ? "New system collection" : "New collection"}</DialogTitle>
        <DialogDescription>
          {editing
            ? "Change the name and description. What the collection needs is kept."
            : system
              ? "A collection for everyone on this server, managed by people who manage collections."
              : "Collections list what you want complete. They never move, copy or delete music."}
        </DialogDescription>
      </DialogHeader>
      <FormField label="Name" error={error}>
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={NAME_MAX} autoComplete="off" data-testid="collection-name" />}
      </FormField>
      {!editing && (
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-sm font-medium">Kind</legend>
          <RadioGroup value={kind} onValueChange={(v) => setKind(v as CollectionKind)} className="grid gap-2">
            {CREATABLE_KINDS.map((k) => (
              <div key={k} className="flex items-start gap-2 rounded-lg border p-3">
                <RadioGroupItem id={`collection-kind-${k}`} value={k} className="mt-0.5" aria-describedby={`collection-kind-${k}-hint`} />
                <div className="grid gap-0.5">
                  <Label htmlFor={`collection-kind-${k}`}>{kindLabel(k)}</Label>
                  <p id={`collection-kind-${k}-hint`} className="text-xs text-muted-foreground">
                    {KIND_DESCRIPTIONS[k]}
                  </p>
                </div>
              </div>
            ))}
          </RadioGroup>
        </fieldset>
      )}
      <FormField label="Description" optional>
        {(control) => (
          <Textarea {...control} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={DESCRIPTION_MAX} rows={3} data-testid="collection-description" />
        )}
      </FormField>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone} disabled={save.isPending}>
          Cancel
        </Button>
        <Button type="submit" disabled={save.isPending} data-testid="collection-save">
          {save.isPending ? "Saving…" : editing ? "Save" : "Create collection"}
        </Button>
      </DialogFooter>
    </form>
  );
}

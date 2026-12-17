"use client";

/**
 * Sonara Blend (Phase 42), W2: save recordings of a Blend to a collection of your own (`POST /blends/{id}/collections/save`):
 * one you can edit, or a new one. Nobody in the Blend learns of it, and nobody else's library changes.
 */
import { useMutation, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { collectionsApi as blendCollections } from "@/lib/blend/collections";
import { collectionsApi, collectionKeys } from "@/lib/collections/api";

const PICKABLE = new Set(["owner", "manage", "edit"]);
const BY_HAND = new Set(["recording_set", "custom"]);

export function SaveToCollectionDialog({
  open,
  onOpenChange,
  blendId,
  keys,
  what,
  defaultName,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  blendId: string;
  /** Recording keys of the Blend. */
  keys: string[];
  /** What is saved, in words ("“Song” by Artist", "12 tracks"). */
  what: string;
  defaultName: string;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">{open && <SaveForm blendId={blendId} keys={keys} what={what} defaultName={defaultName} onDone={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

function SaveForm({ blendId, keys, what, defaultName, onDone }: { blendId: string; keys: string[]; what: string; defaultName: string; onDone: () => void }) {
  const ids = useId();
  const router = useRouter();
  const { user } = useAuth();
  const canMake = hasPermission(user, "collections.use");
  const mine = useQuery({
    queryKey: [...collectionKeys.list({ scope: "mine", state: "active" }), "blend-save"],
    queryFn: () => collectionsApi.list({ scope: "mine", state: "active", limit: 200 }),
    retry: false,
  });
  const choices = (mine.data?.items ?? []).filter((c) => PICKABLE.has(c.access) && BY_HAND.has(c.kind));
  const [target, setTarget] = useState<"new" | "existing">(canMake ? "new" : "existing");
  const [name, setName] = useState(defaultName.slice(0, 200));
  const [collectionId, setCollectionId] = useState<string>("");
  const [error, setError] = useState<string | null>(null);
  const chosen = collectionId || choices[0]?.id || "";
  const save = useMutation({
    mutationFn: () => blendCollections.save(blendId, target === "new" ? { keys, name: name.trim() || undefined } : { keys, collection_id: chosen }),
    onSuccess: (done) => {
      toast.success(`Saved to “${done.collection.name}”.`, {
        description: done.skipped > 0 ? `${done.skipped === 1 ? "1 recording" : `${done.skipped} recordings`} couldn’t be saved.` : undefined,
        action: { label: "Open", onClick: () => router.push(`/collections/${done.collection.id}`) },
      });
      onDone();
    },
    onError: (err) => setError(isApiError(err) ? (Object.values(err.fieldErrors)[0] ?? err.message) : errorMessage(err, "Couldn’t save it.")),
  });
  const nothing = !canMake && choices.length === 0 && !mine.isPending;
  return (
    <form
      className="grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        setError(null);
        if (target === "existing" && !chosen) {
          setError("Choose one of your collections.");
          return;
        }
        save.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>Save to my collections</DialogTitle>
        <DialogDescription>{what}. Only you see this collection change; nobody in the Blend is told.</DialogDescription>
      </DialogHeader>
      {nothing ? (
        <p className="text-sm text-muted-foreground">
          You have no collection you can add to, and your account can’t make collections. <Link href="/collections" className="underline underline-offset-4">Open Collections</Link>
        </p>
      ) : (
        <>
          <RadioGroup value={target} onValueChange={(v) => setTarget(v as "new" | "existing")} aria-label="Where to save it">
            {canMake && (
              <div className="flex items-center gap-2">
                <RadioGroupItem value="new" id={`${ids}-new`} />
                <Label htmlFor={`${ids}-new`} className="font-normal">
                  A new collection
                </Label>
              </div>
            )}
            <div className="flex items-center gap-2">
              <RadioGroupItem value="existing" id={`${ids}-old`} disabled={choices.length === 0} />
              <Label htmlFor={`${ids}-old`} className="font-normal">
                One of my collections{choices.length === 0 && !mine.isPending ? " (you have none to add to)" : ""}
              </Label>
            </div>
          </RadioGroup>
          {target === "new" ? (
            <FormField label="Name">{(control) => <Input {...control} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />}</FormField>
          ) : (
            <FormField label="Collection">
              {(control) => <SelectField {...control} value={chosen} onValueChange={setCollectionId} options={choices.map((c) => ({ value: c.id, label: c.name }))} placeholder={mine.isPending ? "Loading…" : "Choose one"} />}
            </FormField>
          )}
        </>
      )}
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        {!nothing && (
          <Button type="submit" disabled={save.isPending}>
            {save.isPending ? "Saving…" : "Save"}
          </Button>
        )}
      </DialogFooter>
    </form>
  );
}

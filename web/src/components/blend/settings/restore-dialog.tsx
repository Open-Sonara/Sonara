"use client";

/**
 * Sonara Blend (Phase 42), W1: restoring an archived or ended Blend (the owner). One whose end passed, and a Temporary
 * one, asks for a new end (`POST /blends/{id}/restore`).
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { blendsApi } from "@/lib/blend/api";
import { localToIso } from "@/lib/blend/create";
import { blendKeys } from "@/lib/blend/keys";
import type { Blend } from "@/lib/blend/types";

export function RestoreDialog({
  blend,
  open,
  onOpenChange,
  onCloseAutoFocus,
}: {
  blend: Pick<Blend, "id" | "name" | "type" | "status" | "expires_at">;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCloseAutoFocus?: (event: Event) => void;
}) {
  const queryClient = useQueryClient();
  const needsEnd = blend.status === "expired" || (blend.type === "temporary" && (!blend.expires_at || new Date(blend.expires_at) <= new Date()));
  const [ends, setEnds] = useState("");
  const [error, setError] = useState<string | null>(null);
  const restore = useMutation({
    mutationFn: () => blendsApi.restore(blend.id, localToIso(ends) ?? undefined),
    onSuccess: (next) => {
      queryClient.setQueryData(blendKeys.detail(blend.id), next);
      void queryClient.invalidateQueries({ queryKey: blendKeys.list });
      toast.success("Restored. It works as before.");
      onOpenChange(false);
    },
    onError: (e) => {
      if (isApiError(e) && e.fieldErrors.expires_at) setError(e.fieldErrors.expires_at);
      else toast.error(errorMessage(e, "Couldn’t restore it."));
    },
  });
  const check = () => {
    const iso = localToIso(ends);
    if (blend.type === "temporary" && !iso) return "A Temporary Blend needs an end.";
    if (ends && !iso) return "Enter a date and time.";
    if (iso && new Date(iso) <= new Date()) return "Choose an end in the future.";
    return null;
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md" onCloseAutoFocus={onCloseAutoFocus}>
        <DialogHeader>
          <DialogTitle>Restore “{blend.name}”</DialogTitle>
          <DialogDescription>It refreshes and can be changed again, as before it was {blend.status === "expired" ? "over" : "archived"}.</DialogDescription>
        </DialogHeader>
        {needsEnd && (
          <FormField label={blend.type === "temporary" ? "New end" : "New end (optional)"} hint={blend.type === "temporary" ? undefined : "Empty: it doesn’t end."} error={error}>
            {(c) => <Input {...c} type="datetime-local" value={ends} onChange={(e) => setEnds(e.target.value)} />}
          </FormField>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            onClick={() => {
              const problem = needsEnd ? check() : null;
              setError(problem);
              if (!problem) restore.mutate();
            }}
            disabled={restore.isPending}
            data-testid="blend-restore-confirm"
          >
            {restore.isPending ? "Restoring…" : "Restore"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

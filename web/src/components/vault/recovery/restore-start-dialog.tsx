"use client";

/**
 * Sonara Vault (Phase 40), W2: "Preview restore" from the Explorer. The person picks how conflicts are handled (the
 * six policies in plain words, "Only what's missing" first) and, for playlists, whether the recordings they need
 * come back too; Sonara then prepares a preview (`POST /vault/restores/preview`) and the Restore Center opens on it.
 * Nothing changes until the preview is started there.
 */
import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { ApiError, errorMessage } from "@/lib/api/errors";
import { CONFLICT_POLICIES, POLICY_TEXT, restoresApi, selectionText, typeLabel, type ConflictPolicy, type SelectionItem } from "@/lib/vault/restores";
import { Refusal } from "./shared";

export interface Selected extends SelectionItem {
  label: string;
}

function refusalText(error: unknown): string {
  if (error instanceof ApiError && error.status === 403) {
    const type = typeof error.details?.type === "string" ? error.details.type : null;
    return type ? `You can’t restore ${typeLabel(type).toLowerCase()}s from a recovery point.` : error.message;
  }
  return errorMessage(error);
}

/** The policy picker, shared by this dialog and the Restore Center's "Preview again". */
export function PolicyPicker({ value, onChange, name }: { value: ConflictPolicy; onChange: (value: ConflictPolicy) => void; name: string }) {
  const id = useId();
  return (
    <fieldset className="grid gap-2">
      <legend className="mb-1 text-sm font-medium">When something already exists</legend>
      <RadioGroup value={value} onValueChange={(v) => onChange(v as ConflictPolicy)} name={name} className="grid gap-2">
        {CONFLICT_POLICIES.map((policy) => (
          <div key={policy} className="flex items-start gap-2 rounded-lg border p-3">
            <RadioGroupItem id={`${id}-${policy}`} value={policy} className="mt-0.5" aria-describedby={`${id}-${policy}-hint`} />
            <div className="grid gap-0.5">
              <Label htmlFor={`${id}-${policy}`}>
                {POLICY_TEXT[policy].label}
                {policy === "missing_only" && <span className="font-normal text-muted-foreground"> (default)</span>}
              </Label>
              <p id={`${id}-${policy}-hint`} className="text-xs text-muted-foreground text-pretty">
                {POLICY_TEXT[policy].description}
              </p>
            </div>
          </div>
        ))}
      </RadioGroup>
    </fieldset>
  );
}

export function RestoreStartDialog({
  open,
  onOpenChange,
  pointId,
  items,
  canIncludeTracks,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  pointId: string;
  items: Selected[];
  /** `vault.restore`: playlists can bring back the recordings they need. */
  canIncludeTracks: boolean;
}) {
  const router = useRouter();
  const [policy, setPolicy] = useState<ConflictPolicy>("missing_only");
  const [includeTracks, setIncludeTracks] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const tracksId = useId();
  const hasPlaylists = items.some((item) => item.type === "playlist");
  const send = async () => {
    setBusy(true);
    setError(null);
    try {
      const restore = await restoresApi.preview({
        point_id: pointId,
        selection: { items: items.map(({ type, id }) => ({ type, id })), options: hasPlaylists && canIncludeTracks && includeTracks ? { include_tracks: true } : {} },
        conflict_policy: policy,
      });
      onOpenChange(false);
      router.push(`/vault/restores/${restore.id}`);
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onOpenChange={(next) => !busy && onOpenChange(next)}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl" data-testid="vault-restore-start">
        <DialogHeader>
          <DialogTitle>Preview the restore</DialogTitle>
          <DialogDescription>
            {selectionText({ items })} from this recovery point. Sonara works out what would change first; nothing changes until you start the restore from the preview.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-4">
          <PolicyPicker value={policy} onChange={setPolicy} name="explorer-policy" />
          {hasPlaylists && canIncludeTracks && (
            <div className="flex items-start gap-2">
              <Checkbox id={tracksId} checked={includeTracks} onCheckedChange={(v) => setIncludeTracks(v === true)} className="mt-0.5" />
              <Label htmlFor={tracksId} className="grid gap-0.5 font-normal">
                <span className="font-medium">Also restore the recordings these playlists need</span>
                <span className="text-xs text-muted-foreground">Recordings a playlist holds that are gone now come back with it.</span>
              </Label>
            </div>
          )}
          {error !== null && <Refusal title="Couldn’t prepare the preview">{refusalText(error)}</Refusal>}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>
            Cancel
          </Button>
          <Button onClick={() => void send()} disabled={busy || items.length === 0} data-testid="vault-restore-preview">
            {busy ? "Preparing…" : "Preview restore"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

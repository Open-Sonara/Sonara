"use client";

/**
 * Sonara Vault (Phase 40), W2: deleting recycle bin entries permanently. The dialog asks the server what each entry
 * would delete and leave (`POST …/purge/preview`: recordings, files, what still refers to them, the recovery points
 * that still hold them, the protection that runs first) and needs the number of things it deletes typed in, the
 * `confirm` the server checks (for several entries, the sum of their previews' counts). Library items are protected
 * first: while Vault backs them up the dialog says "Protecting first…" (`runProtected`), and a blocked protection
 * deletes nothing.
 */
import { useQueries, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { countOf, entityNoun, plural } from "@/lib/vault/entities";
import { protectionOperationId, protectionText, runProtected } from "@/lib/vault/protected-action";
import {
  bulkConfirmCount,
  confirmMatches,
  purgeRefusal,
  recycleApi,
  recycleKeys,
  resultSummary,
  type BinEntry,
  type BulkPurgeResult,
  type PurgePreview,
} from "@/lib/vault/recycle";
import { formatBytes } from "@/lib/utils/format";
import { Fact, OperationLink, ProtectingNote, Refusal } from "./shared";

type Target = Pick<BinEntry, "id" | "label" | "entity_type">;

const REQUIREMENT_TEXT: Record<string, string> = {
  required: "Sonara Vault backs up what this deletes first. If it can’t, nothing is deleted.",
  best_effort: "Sonara Vault tries to back up what this deletes first, and goes ahead if it can’t.",
  off: "No backup is made first: protection for permanent deletion is turned off in Vault’s settings.",
};

const n = (value: number | undefined) => (value ?? 0).toLocaleString("en-US");

/** What one preview says beyond its consequence: files, references, backups, protection. */
function PreviewFacts({ preview }: { preview: PurgePreview }) {
  const shared = preview.shared;
  const refs = [
    shared.playlist_slots ? `${n(shared.playlist_slots)} playlist ${shared.playlist_slots === 1 ? "slot" : "slots"} in ${countOf(shared.playlists ?? 0, "playlist")}` : null,
    shared.favorites ? `${n(shared.favorites)} ${shared.favorites === 1 ? "like" : "likes"}` : null,
    shared.collection_requirements ? `${n(shared.collection_requirements)} collection ${shared.collection_requirements === 1 ? "requirement" : "requirements"}` : null,
    shared.plays ? `${n(shared.plays)} ${shared.plays === 1 ? "play" : "plays"}` : null,
  ].filter((part): part is string => part !== null);
  const library = preview.entities.recordings > 0 || preview.entities.audio_files > 0;
  return (
    <dl className="grid gap-3 sm:grid-cols-2">
      {library && (
        <Fact term="Deleted">
          {[
            preview.entities.recordings ? countOf(preview.entities.recordings, "track") : null,
            preview.entities.audio_files ? countOf(preview.entities.audio_files, "audio_file") : null,
          ]
            .filter(Boolean)
            .join(", ")}
        </Fact>
      )}
      {library && (
        <Fact term="Files">
          {preview.files.delete
            ? `${n(preview.files.delete)} deleted from the recycle bin folder (${formatBytes(preview.files.delete_bytes)})`
            : "None deleted"}
          {preview.files.left_in_place ? `; ${n(preview.files.left_in_place)} left where ${preview.files.left_in_place === 1 ? "it is" : "they are"}` : ""}
        </Fact>
      )}
      {refs.length > 0 && <Fact term="Still refers to it">{refs.join(", ")}</Fact>}
      {preview.media_backups && preview.media_backups.files > 0 && (
        <Fact term="Audio in recovery points">
          {`${n(preview.media_backups.files)} ${preview.media_backups.files === 1 ? "file is" : "files are"} in ${plural(preview.media_backups.points, "recovery point")}`}
          {preview.media_backups.destinations.length > 0 && ` on ${preview.media_backups.destinations.map((d) => (d.immutable_days ? `${d.name} (locked for ${d.immutable_days} days)` : d.name)).join(", ")}`}
          {"; those copies stay until Vault’s retention removes them."}
        </Fact>
      )}
      {preview.protection && (
        <Fact term="Protection first">{REQUIREMENT_TEXT[preview.protection.requirement] ?? `Protection: ${preview.protection.requirement}`}</Fact>
      )}
    </dl>
  );
}

function PartsBlocker({ preview }: { preview: PurgePreview }) {
  const parts = preview.shared.compilation_parts ?? [];
  if (preview.blockers.length === 0) return null;
  return (
    <Refusal title={preview.blockers.length === 1 ? "This can’t be deleted permanently yet" : "These can’t be deleted permanently yet"} tone="warning">
      {preview.blockers.map((blocker) => (
        <p key={blocker}>{blocker}</p>
      ))}
      {parts.length > 0 && (
        <ul className="list-disc ps-5">
          {parts.slice(0, 10).map((part) => (
            <li key={part.track_id}>
              {part.title ?? "Untitled part"}
              {part.in_recycle_bin ? " (in the recycle bin)" : ""}
            </li>
          ))}
          {parts.length > 10 && <li>and {n(parts.length - 10)} more</li>}
        </ul>
      )}
    </Refusal>
  );
}

export function PurgeDialog({
  entries,
  open,
  onOpenChange,
  onPurged,
}: {
  entries: Target[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Called with the entries that were deleted (or are being, in a job). */
  onPurged?: (ids: string[]) => void;
}) {
  const queryClient = useQueryClient();
  const previews = useQueries({
    queries: entries.map((entry) => ({
      queryKey: recycleKeys.preview(entry.id),
      queryFn: () => recycleApi.purgePreview(entry.id),
      enabled: open,
      staleTime: 0,
      gcTime: 0,
    })),
  });
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [protecting, setProtecting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [failures, setFailures] = useState<{ label: string; error: string }[]>([]);

  const loading = previews.some((q) => q.isPending);
  const failed = previews.find((q) => q.isError);
  const loaded = previews.map((q) => q.data).filter((p): p is PurgePreview => p !== undefined);
  const single = entries.length === 1 ? loaded[0] : undefined;
  const count = bulkConfirmCount(loaded);
  const blocked = single ? single.blockers.length > 0 : loaded.length > 0 && loaded.every((p) => p.blockers.length > 0);
  const ready = !loading && !failed && loaded.length === entries.length && !blocked;
  const matches = ready && confirmMatches(typed, count);

  const reset = () => {
    setTyped("");
    setError(null);
    setFailures([]);
    setProtecting(false);
  };

  const close = (next: boolean) => {
    if (busy) return;
    if (!next) reset();
    onOpenChange(next);
  };

  const done = async (ids: string[], text: string) => {
    await queryClient.invalidateQueries({ queryKey: recycleKeys.all });
    if (ids.length) onPurged?.(ids);
    toast.success(text);
  };

  const submit = async () => {
    setBusy(true);
    setError(null);
    setFailures([]);
    try {
      if (entries.length === 1) {
        const [entry] = entries;
        const result = await runProtected(({ waitForProtection }) => recycleApi.purge(entry!.id, count, { waitForProtection }), () => setProtecting(true));
        await done([entry!.id], result.job ? `“${entry!.label}” is being deleted permanently in a Vault job.` : `“${entry!.label}” was deleted permanently.`);
        reset();
        onOpenChange(false);
      } else {
        const result: BulkPurgeResult = await runProtected(
          ({ waitForProtection }) => recycleApi.purgeMany(entries.map((e) => e.id), count, { waitForProtection }),
          () => setProtecting(true),
        );
        const ok = result.results.filter((r) => r.ok);
        const bad = result.results.filter((r) => !r.ok);
        await done(ok.map((r) => r.entry_id), resultSummary(ok.length, bad.length, "deleted permanently"));
        if (bad.length) {
          const labels = new Map(entries.map((e) => [e.id, e.label]));
          setFailures(bad.map((r) => ({ label: labels.get(r.entry_id) ?? "An entry", error: r.error ?? "It couldn’t be deleted." })));
          setTyped("");
          await Promise.all(entries.map((e) => queryClient.invalidateQueries({ queryKey: recycleKeys.preview(e.id) })));
        } else {
          reset();
          onOpenChange(false);
        }
      }
    } catch (err) {
      setError(err);
      const refusal = purgeRefusal(err);
      if (refusal?.count !== undefined) {
        setTyped("");
        await Promise.all(previews.map((q) => q.refetch()));
      }
    } finally {
      setBusy(false);
      setProtecting(false);
    }
  };

  const protection = error ? protectionText(error) : null;
  const refusal = error && !protection ? purgeRefusal(error) : null;
  const title = entries.length === 1 ? `Delete “${entries[0]!.label}” permanently?` : `Delete ${n(entries.length)} entries permanently?`;

  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl" data-testid="vault-purge-dialog">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            This can’t be undone from the recycle bin. Check what it deletes and leaves, then type the number of things it deletes.
          </DialogDescription>
        </DialogHeader>

        {loading && (
          <LoadingRegion label="Checking what this deletes">
            <ListSkeleton rows={2} />
          </LoadingRegion>
        )}
        {failed && <ErrorState error={failed.error} title="Couldn’t check what this deletes" onRetry={() => void failed.refetch()} />}

        {!loading && !failed && single && (
          <div className="grid gap-3">
            <p className="text-pretty">{single.consequence}</p>
            <PreviewFacts preview={single} />
            {single.items.length > 1 && (
              <details className="rounded-lg border p-2">
                <summary className="cursor-pointer py-1 font-medium">What’s included ({n(single.count)})</summary>
                <ul className="mt-1 grid gap-0.5 ps-1">
                  {single.items.map((item) => (
                    <li key={item.entry_id}>
                      {item.label} <span className="text-muted-foreground">({entityNoun(item.entity_type)})</span>
                    </li>
                  ))}
                  {single.count > single.items.length && <li className="text-muted-foreground">and {n(single.count - single.items.length)} more</li>}
                </ul>
              </details>
            )}
            <PartsBlocker preview={single} />
          </div>
        )}

        {!loading && !failed && entries.length > 1 && (
          <ul className="grid gap-2">
            {loaded.map((preview) => (
              <li key={preview.entry_id} className="grid gap-1 rounded-lg border p-2">
                <p className="font-medium">
                  {preview.label} <span className="font-normal text-muted-foreground">({plural(preview.count, "item")})</span>
                </p>
                <p className="text-muted-foreground text-pretty">{preview.consequence}</p>
                {preview.blockers.length > 0 && <p className="font-medium">{preview.blockers.join(" ")} It’s skipped.</p>}
              </li>
            ))}
          </ul>
        )}

        {failures.length > 0 && (
          <Refusal title={`${plural(failures.length, "entry", "entries")} couldn’t be deleted`}>
            <ul className="list-disc ps-5">
              {failures.map((f) => (
                <li key={f.label + f.error}>
                  {f.label}: {f.error}
                </li>
              ))}
            </ul>
          </Refusal>
        )}
        {protection && (
          <Refusal title="Nothing was deleted" action={<OperationLink operationId={protectionOperationId(error)} />}>
            <p>{protection}</p>
          </Refusal>
        )}
        {refusal && (
          <Refusal title={refusal.title}>
            <p>{refusal.text}</p>
          </Refusal>
        )}
        {error !== null && !protection && !refusal && (
          <Refusal title="It couldn’t be deleted permanently">
            <p>{errorMessage(error)}</p>
          </Refusal>
        )}
        <ProtectingNote active={protecting} />

        {ready && (
          <FormField label={`Type ${n(count)} to confirm`} hint={entries.length > 1 ? "The number of things all of these delete together." : undefined}>
            {(control) => (
              <Input
                {...control}
                value={typed}
                onChange={(event) => setTyped(event.target.value)}
                inputMode="numeric"
                autoComplete="off"
                disabled={busy}
                className="max-w-40"
              />
            )}
          </FormField>
        )}

        <DialogFooter>
          <Button variant="outline" onClick={() => close(false)} disabled={busy}>
            Cancel
          </Button>
          <Button variant="destructive" onClick={() => void submit()} disabled={!matches || busy}>
            {busy ? (protecting ? "Protecting first…" : "Deleting…") : "Delete permanently"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Layers } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { ErrorState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { canManageCollection } from "@/lib/collections/labels";
import {
  collectionStorageApi,
  collectionStorageKeys,
  locationText,
  MEDIA_OPTIONS,
  replicationText,
  ROLE_OPTIONS,
  type ReplicaMedia,
  type ReplicaRole,
} from "@/lib/collections/storage";
import type { Collection } from "@/lib/collections/types";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { jobHref, JOB_STATE_LABELS, jobStateTone } from "@/lib/storage/jobs";

/**
 * A collection's cloud replication (§51.33), apart from what it owns: how many of its owned recordings have a verified
 * copy elsewhere, per location, and the replications asked for it. Storage managers can replicate it (a Sonara
 * Storage replication job, estimated first).
 */
export function CollectionReplication({ collection }: { collection: Collection }) {
  const user = useCurrentUser();
  const [open, setOpen] = useState(false);
  const status = useQuery({ queryKey: collectionStorageKeys.replication(collection.id), queryFn: () => collectionStorageApi.replication(collection.id) });
  const storageManager = hasPermission(user, "storage.manage");
  const canReplicate = storageManager && canManageCollection(collection.access) && collection.state !== "archived";

  return (
    <section aria-labelledby="collection-replication-title" className="grid gap-3 rounded-2xl border bg-card p-4" data-testid="collection-replication">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid gap-1">
          <h3 id="collection-replication-title" className="font-semibold">
            Cloud replication
          </h3>
          <p className="text-sm text-muted-foreground">Copies on other storage, counted apart from what the collection owns: a copy never makes a recording owned.</p>
        </div>
        {canReplicate && (
          <Button variant="outline" onClick={() => setOpen(true)} data-testid="collection-replicate">
            <Layers aria-hidden /> Replicate…
          </Button>
        )}
      </div>
      {status.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      {status.isError && <ErrorState error={status.error} title="Couldn’t load the replication" onRetry={() => void status.refetch()} />}
      {status.data && (
        <>
          <p className="text-sm" data-testid="collection-replication-summary">
            With a verified copy elsewhere: {replicationText(status.data)}
            {status.data.owned > 0 && status.data.cloud !== status.data.replicated ? `; in the cloud: ${status.data.cloud.toLocaleString("en-US")}` : ""}
          </p>
          {status.data.by_location.length > 0 && (
            <ul className="grid gap-1 text-sm" aria-label="Copies per location">
              {status.data.by_location.map((entry) => (
                <li key={entry.location.id}>{locationText(entry)}</li>
              ))}
            </ul>
          )}
          {status.data.jobs.length > 0 && (
            <ul className="grid gap-1.5" aria-label="Replications asked for this collection">
              {status.data.jobs.map((job) => (
                <li key={job.job_id} className="flex flex-wrap items-center gap-2 text-sm">
                  <ToneBadge tone={jobStateTone(job.state)}>{JOB_STATE_LABELS[job.state] ?? job.state}</ToneBadge>
                  {storageManager ? (
                    <Link href={jobHref("replication", job.job_id)} className="underline underline-offset-4">
                      {job.name ?? "Replication"}
                    </Link>
                  ) : (
                    <span>{job.name ?? "Replication"}</span>
                  )}
                  <span className="text-muted-foreground">
                    {job.items_done.toLocaleString("en-US")} of {job.items_total.toLocaleString("en-US")} files
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {!storageManager && canManageCollection(collection.access) && <p className="text-sm text-muted-foreground">Replicating a collection needs a storage manager (Settings → Storage).</p>}
      <ReplicateDialog collection={collection} open={open} onOpenChange={setOpen} />
    </section>
  );
}

function ReplicateDialog({ collection, open, onOpenChange }: { collection: Collection; open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg" data-testid="collection-replicate-dialog">
        {open && <ReplicateForm collection={collection} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function ReplicateForm({ collection, onDone }: { collection: Collection; onDone: () => void }) {
  const queryClient = useQueryClient();
  const locations = useQuery({ queryKey: storageKeys.locations, queryFn: () => storageApi.locations(), staleTime: 60_000 });
  const usable = (locations.data?.items ?? []).filter((l) => l.enabled && l.mode === "read_write");
  const [locationId, setLocationId] = useState<string>("");
  const [role, setRole] = useState<ReplicaRole>("replica");
  const [media, setMedia] = useState<ReplicaMedia>("audio");
  const [variants, setVariants] = useState(false);
  const [later, setLater] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [started, setStarted] = useState<string | null>(null);
  const replicate = useMutation({
    mutationFn: () => collectionStorageApi.replicate(collection.id, { location_id: locationId, options: { role, media, variants, defer: later ? "billing_period" : "now" } }),
    onSuccess: (job) => {
      void queryClient.invalidateQueries({ queryKey: collectionStorageKeys.replication(collection.id) });
      toast.success("Estimating the copy");
      setStarted(job.url);
    },
    onError: (e) => setError(errorMessage(e, "Couldn’t start the replication.")),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!locationId) {
      setError("Choose a storage location.");
      return;
    }
    setError(null);
    replicate.mutate();
  };

  if (started) {
    return (
      <>
        <DialogHeader>
          <DialogTitle>Estimating the copy</DialogTitle>
          <DialogDescription>Sonara is working out what to copy, how much space it takes and what it’s estimated to cost. Review the estimate and start it from its page; files already there aren’t copied again.</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" onClick={onDone}>
            Close
          </Button>
          <Button asChild>
            <Link href={started}>Review and start</Link>
          </Button>
        </DialogFooter>
      </>
    );
  }

  return (
    <form onSubmit={submit} className="grid gap-4" noValidate>
      <DialogHeader>
        <DialogTitle>Replicate “{collection.name}”</DialogTitle>
        <DialogDescription>Copies the recordings the collection owns to a storage location, verified. Quotas, budgets and transfer windows apply; the estimate comes first.</DialogDescription>
      </DialogHeader>
      <FormField label="Storage location" error={error} hint={locations.isError ? "Couldn’t load the storage locations." : usable.length === 0 && !locations.isPending ? "No enabled, writable storage location yet (Settings → Storage)." : undefined}>
        {(c) => (
          <SelectField<string>
            {...c}
            value={locationId}
            onValueChange={(v) => {
              setLocationId(v);
              setError(null);
            }}
            placeholder={locations.isPending ? "Loading…" : "Choose a location"}
            options={usable.map((l) => ({ value: l.id, label: `${l.name} (${l.provider.name})` }))}
          />
        )}
      </FormField>
      <FormField label="Copy kind" hint={ROLE_OPTIONS.find((o) => o.value === role)?.description}>
        {(c) => <SelectField<ReplicaRole> {...c} value={role} onValueChange={setRole} options={ROLE_OPTIONS} />}
      </FormField>
      <FormField label="Files">
        {(c) => <SelectField<ReplicaMedia> {...c} value={media} onValueChange={setMedia} options={MEDIA_OPTIONS} />}
      </FormField>
      <div className="grid gap-2">
        <Label className="flex items-center gap-2.5 font-normal">
          <Checkbox checked={variants} onCheckedChange={(on) => setVariants(on === true)} />
          Streaming variants too (when this server makes them)
        </Label>
        <Label className="flex items-center gap-2.5 font-normal">
          <Checkbox checked={later} onCheckedChange={(on) => setLater(on === true)} />
          Wait for the next billing period
        </Label>
      </div>
      <p className="text-xs text-muted-foreground">Costs are Sonara’s estimates from the prices entered for the location, not the provider’s bill.</p>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={replicate.isPending} data-testid="collection-replicate-submit">
          Estimate the copy
        </Button>
      </DialogFooter>
    </form>
  );
}

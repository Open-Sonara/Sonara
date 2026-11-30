"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { LoadMore } from "@/components/library/cards";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { selectionComplete } from "@/lib/storage/jobs";
import type { IntegrityCheck, IntegrityResult, Selection } from "@/lib/storage/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { SelectionPicker } from "./selection-picker";
import { BackToStorage, ChoiceCards, useStorageLocations } from "./storage-common";

export const RESULT_LABELS: Record<IntegrityResult, string> = {
  ok: "OK",
  mismatch: "Doesn’t match",
  missing: "Missing",
  error: "Couldn’t check",
  skipped: "Skipped",
};

const RESULT_TONES: Record<IntegrityResult, Tone> = { ok: "good", mismatch: "bad", missing: "bad", error: "warning", skipped: "neutral" };

const METHOD_LABELS: Record<IntegrityCheck["method"], string> = {
  sha256: "SHA-256",
  provider_checksum: "Provider checksum",
  content_md5: "Content-MD5",
  size: "Size",
};

const ALL = "all";

export function IntegrityPage() {
  const [result, setResult] = useState<IntegrityResult | typeof ALL>(ALL);
  const [locationId, setLocationId] = useState<string>(ALL);
  const [verifying, setVerifying] = useState(false);
  const locations = useStorageLocations();
  const summary = useQuery({ queryKey: storageKeys.integritySummary, queryFn: storageApi.integritySummary });
  const checks = useInfiniteQuery({
    queryKey: storageKeys.integrity(result, locationId),
    queryFn: ({ pageParam }) =>
      storageApi.integrity({ result: result === ALL ? undefined : result, location_id: locationId === ALL ? undefined : locationId, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const rows = checks.data?.pages.flatMap((p) => p.items) ?? [];
  const filtered = result !== ALL || locationId !== ALL;

  return (
    <div className="grid min-w-0 gap-6">
      <BackToStorage />
      <PageIntro
        title="Integrity"
        description="Sonara checks stored copies against their checksums or sizes. A copy that fails is used for playback only when nothing else works, and administrators are notified."
        actions={
          <Button onClick={() => setVerifying(true)}>
            <ShieldCheck aria-hidden /> Verify now
          </Button>
        }
      />
      <SettingsSection title="Last 7 days">
        {summary.isPending ? (
          <Skeleton className="h-20" />
        ) : summary.isError ? (
          <ErrorState error={summary.error} title="Couldn’t load the summary" onRetry={() => void summary.refetch()} />
        ) : (
          <dl className="grid grid-cols-1 gap-3 sm:grid-cols-3" data-testid="integrity-summary">
            <div className="rounded-xl border p-3">
              <dt className="text-xs text-muted-foreground">Checked</dt>
              <dd className="text-lg font-semibold tabular-nums">{summary.data.checked_7d.toLocaleString("en-US")}</dd>
            </div>
            <div className="rounded-xl border p-3">
              <dt className="text-xs text-muted-foreground">Failed</dt>
              <dd className={summary.data.failed_7d > 0 ? "text-lg font-semibold text-destructive tabular-nums" : "text-lg font-semibold tabular-nums"}>{summary.data.failed_7d.toLocaleString("en-US")}</dd>
            </div>
            <div className="rounded-xl border p-3">
              <dt className="text-xs text-muted-foreground">Last check</dt>
              <dd className="text-lg font-semibold" title={formatDateTime(summary.data.last_checked_at)}>
                {summary.data.last_checked_at ? formatRelativeTime(summary.data.last_checked_at) : "Never"}
              </dd>
            </div>
          </dl>
        )}
      </SettingsSection>
      <SettingsSection title="Results" description="Newest first. A daily sample is checked automatically.">
        <div className="grid gap-2 sm:grid-cols-2">
          <SelectField
            aria-label="Show results"
            value={result}
            onValueChange={setResult}
            options={[{ value: ALL, label: "All results" }, ...(Object.keys(RESULT_LABELS) as IntegrityResult[]).map((r) => ({ value: r, label: RESULT_LABELS[r] }))]}
          />
          <SelectField
            aria-label="Show results from"
            value={locationId}
            onValueChange={setLocationId}
            options={[{ value: ALL, label: "Every location" }, ...(locations.data?.items ?? []).map((l) => ({ value: l.id, label: l.name }))]}
          />
        </div>
        {checks.isPending ? (
          <ListSkeleton rows={3} />
        ) : checks.isError ? (
          <ErrorState error={checks.error} title="Couldn’t load the results" onRetry={() => void checks.refetch()} />
        ) : rows.length === 0 ? (
          <EmptyState icon={ShieldCheck} title={filtered ? "No results like that" : "No checks yet"} description={filtered ? "Choose other filters." : "Results appear here after the daily sample, or after “Verify now”."} />
        ) : (
          <>
            <ul className="grid gap-1.5" aria-label="Integrity results" data-testid="integrity-results">
              {rows.map((c) => (
                <li key={c.id} className="grid min-w-0 gap-1 rounded-lg border bg-background/40 px-3 py-2" data-testid="integrity-row">
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <ToneBadge tone={RESULT_TONES[c.result] ?? "neutral"}>{RESULT_LABELS[c.result] ?? c.result}</ToneBadge>
                    {c.track ? (
                      <Link href={`/tracks/${c.track.id}`} className="min-w-0 truncate text-sm font-medium underline-offset-4 hover:underline">
                        {c.track.title}
                      </Link>
                    ) : (
                      <span className="text-sm font-medium">{c.asset_type}</span>
                    )}
                    <span className="text-xs text-muted-foreground">on {c.location.name}</span>
                    <span className="ml-auto text-xs text-muted-foreground" title={formatDateTime(c.checked_at)}>
                      {formatRelativeTime(c.checked_at)}
                    </span>
                  </div>
                  <p className="min-w-0 text-xs break-all text-muted-foreground">
                    {METHOD_LABELS[c.method] ?? c.method} · {c.object_key}
                  </p>
                  {c.detail && <p className="text-xs">{c.detail}</p>}
                </li>
              ))}
            </ul>
            <LoadMore hasMore={Boolean(checks.hasNextPage)} loading={checks.isFetchingNextPage} onLoad={() => void checks.fetchNextPage()} label="Load older results" />
          </>
        )}
      </SettingsSection>
      {verifying && <VerifyDialog onClose={() => setVerifying(false)} />}
    </div>
  );
}

function VerifyDialog({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const locations = useStorageLocations();
  const [mode, setMode] = useState<"location" | "selection">("location");
  const [locationId, setLocationId] = useState<string>("");
  const [selection, setSelection] = useState<Selection>({ kind: "albums", ids: [] });
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [scope, setScope] = useState<"all" | "sample">("sample");
  const [sample, setSample] = useState<number>(100);
  const sampleOk = scope === "all" || (Number.isInteger(sample) && sample >= 1 && sample <= 100_000);
  const ready = sampleOk && (mode === "location" ? Boolean(locationId) : selectionComplete(selection));
  const verify = useMutation({
    mutationFn: () => {
      const size = scope === "sample" ? sample : undefined;
      return storageApi.verify(mode === "location" ? { location_id: locationId, sample: size } : { selection, sample: size });
    },
    onSuccess: ({ queued }) => {
      toast.success(queued === 0 ? "Nothing to check there." : `${queued.toLocaleString("en-US")} ${queued === 1 ? "check" : "checks"} queued`, {
        description: queued === 0 ? undefined : "Results appear here as they finish.",
      });
      void queryClient.invalidateQueries({ queryKey: ["storage", "integrity"] });
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start the checks.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !verify.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="verify-dialog">
        <DialogHeader>
          <DialogTitle>Verify stored files</DialogTitle>
          <DialogDescription>Each copy is read back and compared with its checksum, or its size when no checksum is known. This runs in the background.</DialogDescription>
        </DialogHeader>
        <ChoiceCards<"location" | "selection">
          value={mode}
          onChange={setMode}
          label="What to verify"
          columns={2}
          choices={[
            { value: "location", label: "A storage location", description: "Copies stored there." },
            { value: "selection", label: "Some music", description: "Tracks, albums, artists, playlists or folders." },
          ]}
        />
        {mode === "location" ? (
          <FormField label="Location">
            {(c) => (
              <SelectField
                {...c}
                value={locationId}
                placeholder="Choose a storage location"
                onValueChange={setLocationId}
                options={(locations.data?.items ?? []).filter((l) => l.enabled).map((l) => ({ value: l.id, label: l.name }))}
              />
            )}
          </FormField>
        ) : (
          <SelectionPicker value={selection} onChange={setSelection} labels={labels} onLabel={(id, label) => setLabels((l) => ({ ...l, [id]: label }))} />
        )}
        <FormField label="How much" hint={scope === "all" ? "Reading everything back can take long and, on paid storage, costs downloads." : "Random files from it, between 1 and 100,000."} error={sampleOk ? null : "Enter a whole number between 1 and 100,000."}>
          {(c) => (
            <div className="grid gap-2 sm:grid-cols-2">
              <SelectField
                {...c}
                value={scope}
                onValueChange={setScope}
                options={[
                  { value: "sample", label: "A random sample" },
                  { value: "all", label: "Everything" },
                ]}
              />
              {scope === "sample" && <NumberInput value={sample} onValueChange={setSample} aria-label="Sample size" suffix="files" />}
            </div>
          )}
        </FormField>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={verify.isPending}>
            Cancel
          </Button>
          <Button onClick={() => verify.mutate()} disabled={!ready || verify.isPending}>
            {verify.isPending ? "Starting…" : "Verify"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, Check, ExternalLink, Lock, RefreshCw, Search } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { ScoreBadge } from "@/components/imports/import-badges";
import { useMatchThresholds } from "@/components/imports/use-match-thresholds";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { tracksApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Enrichment, MbCandidate } from "@/lib/api/types";
import { CANDIDATE_VERDICT_LABELS, candidateExplanation, candidateVerdict } from "@/lib/imports/find";
import { ENRICHMENT_STATUS, candidateDetails, enrichmentSummary, lookupErrorMessage, nextLookupText, sortCandidates } from "@/lib/metadata/enrichment";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import { useRefreshCatalog } from "./use-metadata-actions";

const TONE = {
  neutral: "border-border bg-muted/50 text-muted-foreground",
  good: "border-success/40 bg-success/10 text-success",
  warn: "border-warning/40 bg-warning/10 text-warning",
  bad: "border-destructive/40 bg-destructive/10 text-destructive",
} as const;

const mbLink = (kind: "recording" | "release", id: string) => `https://musicbrainz.org/${kind}/${encodeURIComponent(id)}`;

/** One MusicBrainz candidate: details, score with explanation, and "Use this". */
export function MbCandidateRow({
  candidate,
  durationMs,
  onUse,
  busy,
  pending,
  current,
}: {
  candidate: MbCandidate;
  durationMs: number | null;
  onUse: () => void;
  busy: boolean;
  pending: boolean;
  current?: boolean;
}) {
  const thresholds = useMatchThresholds();
  const verdict = candidateVerdict(candidate.score, thresholds);
  const explanation = candidateExplanation(candidate.factors, { hasAlbum: Boolean(candidate.album), hasDuration: Boolean(durationMs) });
  return (
    <li className={cn("flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border bg-background/40 p-3", current && "border-brand/50")} data-testid="mb-candidate">
      <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
        <a
          href={mbLink("recording", candidate.recording_id)}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex max-w-full items-center gap-1 rounded-sm text-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
        >
          <span className="truncate">
            {candidate.title} <span className="font-normal text-muted-foreground">· {candidate.artist}</span>
          </span>
          <ExternalLink className="size-3 shrink-0 text-muted-foreground" aria-hidden />
        </a>
        <p className="truncate text-xs text-muted-foreground">{candidateDetails(candidate)}</p>
        <p className="text-xs">
          <span className={cn("font-medium", verdict === "confident" ? "text-success" : verdict === "possible" ? "text-warning" : "text-muted-foreground")}>
            {CANDIDATE_VERDICT_LABELS[verdict]}
          </span>
          {explanation && <span className="text-muted-foreground"> · {explanation}</span>}
        </p>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <ScoreBadge score={candidate.score} factors={candidate.factors} entry={{ album: candidate.album, duration_ms: durationMs }} thresholds={thresholds} label={`${candidate.title} on MusicBrainz`} />
        {current ? (
          <span className="flex items-center gap-1 text-xs font-medium text-success">
            <Check className="size-3.5" aria-hidden /> In use
          </span>
        ) : (
          <Button size="sm" variant={verdict === "none" ? "outline" : "default"} disabled={busy} onClick={onUse} aria-label={`Use “${candidate.title}” by ${candidate.artist}`}>
            {pending ? "Applying…" : "Use this"}
          </Button>
        )}
      </div>
    </li>
  );
}

function StatusCard({ enrichment }: { enrichment: Enrichment }) {
  const info = ENRICHMENT_STATUS[enrichment.status];
  const summary = enrichmentSummary(enrichment);
  const next = nextLookupText(enrichment.next_attempt_at);
  return (
    <div className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="enrichment-status">
      <div className="flex flex-wrap items-center gap-2">
        <span className={cn("inline-flex h-6 items-center rounded-full border px-2 text-xs font-medium", TONE[info?.tone ?? "neutral"])} data-testid="enrichment-status-label">
          {info?.label ?? enrichment.status}
        </span>
        {summary && <span className="text-xs text-muted-foreground">{summary}</span>}
      </div>
      <p className="text-sm text-muted-foreground text-pretty">{info?.description}</p>
      {enrichment.last_error && (
        <p className="text-xs text-destructive">
          Last error: <span className="break-words">{enrichment.last_error}</span>
        </p>
      )}
      <p className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
        {enrichment.attempted_at && <span>Last lookup {formatDateTime(enrichment.attempted_at)}</span>}
        {next && enrichment.status !== "rejected" && <span>{next}</span>}
        {enrichment.recording_id && (
          <a href={mbLink("recording", enrichment.recording_id)} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 underline-offset-4 hover:text-foreground hover:underline">
            Recording on MusicBrainz <ExternalLink className="size-3" aria-hidden />
          </a>
        )}
        {enrichment.release_id && (
          <a href={mbLink("release", enrichment.release_id)} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 underline-offset-4 hover:text-foreground hover:underline">
            Release <ExternalLink className="size-3" aria-hidden />
          </a>
        )}
      </p>
    </div>
  );
}

/** The editor's MusicBrainz tab: status, look up now, search, choose or reject. */
export function EnrichmentPanel({ trackId, title, artist, durationMs }: { trackId: string; title: string; artist: string; durationMs: number | null }) {
  const queryClient = useQueryClient();
  const refresh = useRefreshCatalog();
  const enrichment = useQuery({ queryKey: queryKeys.trackEnrichment(trackId), queryFn: () => tracksApi.enrichment(trackId) });
  const [searchTitle, setSearchTitle] = useState(title);
  const [searchArtist, setSearchArtist] = useState(artist);
  const [submitted, setSubmitted] = useState<{ title: string; artist: string } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [rejecting, setRejecting] = useState(false);

  const search = useQuery({
    queryKey: queryKeys.enrichmentSearch(trackId, submitted?.title ?? "", submitted?.artist ?? ""),
    queryFn: ({ signal }) => tracksApi.searchEnrichment(trackId, { title: submitted!.title || undefined, artist: submitted!.artist || undefined }, signal),
    enabled: submitted !== null,
    retry: false,
    staleTime: 60_000,
  });

  const applied = (result: Enrichment) => {
    queryClient.setQueryData(queryKeys.trackEnrichment(trackId), result);
    void refresh();
  };
  const lookup = useMutation({
    mutationFn: () => tracksApi.refreshEnrichment(trackId),
    onSuccess: (result) => {
      setProblem(null);
      applied(result);
      toast.success(`MusicBrainz: ${ENRICHMENT_STATUS[result.status]?.label.toLowerCase() ?? result.status}`);
    },
    onError: (error) => setProblem(lookupErrorMessage(isApiError(error) ? error.status : undefined, errorMessage(error))),
  });
  const use = useMutation({
    mutationFn: (c: MbCandidate) => tracksApi.applyEnrichment(trackId, { recording_id: c.recording_id, release_id: c.release_id }),
    onSuccess: (result) => {
      setProblem(null);
      applied(result);
      toast.success("MusicBrainz match applied. Locked fields were left as they are.");
    },
    onError: (error) => setProblem(isApiError(error) && error.status === 503 ? lookupErrorMessage(503, "") : errorMessage(error, "Couldn’t apply that match.")),
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setSubmitted({ title: searchTitle.trim(), artist: searchArtist.trim() });
  };

  if (enrichment.isPending) return <Skeleton className="h-40" />;
  if (enrichment.isError) return <ErrorState error={enrichment.error} title="Couldn’t load the MusicBrainz status" onRetry={() => void enrichment.refetch()} />;
  const e = enrichment.data;
  const reviewCandidates = e.status === "review" ? sortCandidates(e.candidates) : [];
  const searchError = search.isError ? lookupErrorMessage(isApiError(search.error) ? search.error.status : undefined, errorMessage(search.error)) : null;

  return (
    <div className="grid min-w-0 gap-5" data-testid="enrichment-panel">
      <p className="flex items-start gap-2 text-xs text-muted-foreground">
        <Lock className="mt-0.5 size-3.5 shrink-0" aria-hidden />
        <span>
          MusicBrainz fills in details by precedence; <span className="font-medium text-foreground">locked fields are never changed</span>. Sonara sends the
          title, artist names and ISRC, never your files.
        </span>
      </p>
      <FormAlert>{problem}</FormAlert>
      <StatusCard enrichment={e} />
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" onClick={() => lookup.mutate()} disabled={lookup.isPending}>
          <RefreshCw className={cn(lookup.isPending && "animate-spin")} aria-hidden /> {lookup.isPending ? "Looking up…" : "Look up now"}
        </Button>
        {e.status !== "rejected" && (
          <Button type="button" variant="ghost" className="text-destructive" onClick={() => setRejecting(true)}>
            <Ban aria-hidden /> Reject match
          </Button>
        )}
      </div>

      {reviewCandidates.length > 0 && (
        <section className="grid min-w-0 gap-2" aria-labelledby="mb-review-title">
          <h3 id="mb-review-title" className="text-sm font-medium">
            Likely matches to check
          </h3>
          <ul className="grid gap-2" aria-label="Likely matches">
            {reviewCandidates.map((c) => (
              <MbCandidateRow
                key={`${c.recording_id}-${c.release_id}`}
                candidate={c}
                durationMs={durationMs}
                busy={use.isPending}
                pending={use.isPending && use.variables?.recording_id === c.recording_id}
                onUse={() => use.mutate(c)}
              />
            ))}
          </ul>
        </section>
      )}

      <section className="grid min-w-0 gap-3" aria-labelledby="mb-search-title">
        <h3 id="mb-search-title" className="text-sm font-medium">
          Search MusicBrainz
        </h3>
        <form noValidate onSubmit={submit} className="grid min-w-0 gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-end">
          <FormField label="Title">{(control) => <Input {...control} value={searchTitle} onChange={(ev) => setSearchTitle(ev.target.value)} />}</FormField>
          <FormField label="Artist">{(control) => <Input {...control} value={searchArtist} onChange={(ev) => setSearchArtist(ev.target.value)} />}</FormField>
          <Button type="submit" variant="outline" disabled={search.isFetching || (!searchTitle.trim() && !searchArtist.trim())}>
            <Search aria-hidden /> {search.isFetching ? "Searching…" : "Search"}
          </Button>
        </form>
        {searchError && <FormAlert>{searchError}</FormAlert>}
        {submitted && search.isSuccess && (
          search.data.items.length === 0 ? (
            <p className="text-sm text-muted-foreground">MusicBrainz has nothing for that search. Try fewer words or a different spelling.</p>
          ) : (
            <ul className="grid gap-2" aria-label="Search results">
              {sortCandidates(search.data.items).map((c) => (
                <MbCandidateRow
                  key={`${c.recording_id}-${c.release_id}`}
                  candidate={c}
                  durationMs={durationMs}
                  current={e.status === "matched" && e.recording_id === c.recording_id && e.release_id === c.release_id}
                  busy={use.isPending}
                  pending={use.isPending && use.variables?.recording_id === c.recording_id}
                  onUse={() => use.mutate(c)}
                />
              ))}
            </ul>
          )
        )}
      </section>

      <ConfirmDialog
        open={rejecting}
        onOpenChange={setRejecting}
        title="Reject the MusicBrainz match?"
        description="The MusicBrainz values are removed from this track and it won’t be looked up automatically again. You can still look it up or pick a recording here later."
        confirmLabel="Reject match"
        destructive
        onConfirm={async () => {
          try {
            applied(await tracksApi.rejectEnrichment(trackId));
            toast.success("Match rejected; automatic lookups stopped for this track.");
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t reject the match."));
            throw error;
          }
        }}
      />
    </div>
  );
}

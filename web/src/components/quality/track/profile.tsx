"use client";

/**
 * Sonara Quality (Phase 36), QP: the effective quality profile and where it comes from, the current and desired tier,
 * compliance with reasons; actions Accept fallback permanently and Approve temporary fallback (quality managers), and
 * the recording's own profile. Owned by QP.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { formatDateTime } from "@/lib/utils/format";
import { qualityKeys } from "@/lib/quality/api";
import {
  COMPLIANCE_LABELS,
  COMPLIANCE_TONES,
  DIMENSION_LABELS,
  FALLBACK_MODE_LABELS,
  PROVENANCE_LABELS,
  qualityProfileKeys,
  qualityProfilesApi,
  sourceSentence,
  TIER_KIND_LABELS,
  type Dimension,
  type TierRef,
  type TrackQuality,
} from "@/lib/quality/profiles";
import type { QualityPart, QualityPartProps } from "./types";

const INHERIT = "__inherit";

export const trackProfileKey = (trackId: string) => [...qualityKeys.track(trackId), "profile"] as const;

function tierText(tier: TierRef | null): string {
  if (!tier) return "No tier";
  return `${tier.label} (${TIER_KIND_LABELS[tier.kind].toLowerCase()})`;
}

const STATE_TONES: Record<Dimension["state"], "good" | "warning" | "bad" | "neutral"> = { pass: "good", warning: "warning", fail: "bad", unknown: "neutral", not_applicable: "neutral" };
const STATE_LABELS: Record<Dimension["state"], string> = { pass: "Passes", warning: "Warning", fail: "Fails", unknown: "Unknown", not_applicable: "Not applicable" };

function Dimensions({ dimensions }: { dimensions: Dimension[] }) {
  const shown = dimensions.filter((d) => d.state !== "not_applicable");
  if (shown.length === 0) return null;
  return (
    <details className="rounded-lg border px-3 py-2">
      <summary className="cursor-pointer text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring">Why</summary>
      <ul className="grid gap-2 pt-2" aria-label="Quality dimensions">
        {shown.map((d) => (
          <li key={d.key} className="grid gap-0.5 text-sm">
            <span className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{DIMENSION_LABELS[d.key] ?? d.key}</span>
              <ToneBadge tone={STATE_TONES[d.state]}>{STATE_LABELS[d.state]}</ToneBadge>
              {d.provenance !== "unknown" && <span className="text-xs text-muted-foreground">{PROVENANCE_LABELS[d.provenance]}</span>}
            </span>
            {d.reasons.length > 0 && <span className="text-muted-foreground">{d.reasons.join(" ")}</span>}
          </li>
        ))}
      </ul>
    </details>
  );
}

function AssignOwn({ data }: { data: TrackQuality }) {
  const queryClient = useQueryClient();
  const profiles = useQuery({ queryKey: qualityProfileKeys.list, queryFn: qualityProfilesApi.list, staleTime: 60_000 });
  const own = data.profile?.source === "track" ? data.profile.id : null;
  const assign = useMutation({
    mutationFn: (profileId: string | null) => qualityProfilesApi.setTrackProfile(data.track_id, profileId),
    onSuccess: (next) => {
      queryClient.setQueryData(trackProfileKey(data.track_id), next);
      void queryClient.invalidateQueries({ queryKey: qualityProfileKeys.all });
      toast.success(next.profile?.source === "track" ? `This recording now uses “${next.profile.name}”.` : "This recording follows its inherited profile again.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change this recording’s profile.")),
  });
  const choices = (profiles.data?.items ?? []).filter((p) => p.scope === "system" && !p.needs_review);
  return (
    <FormField label="This recording’s own profile" hint="Overrides the album, artist, genre, folder and server default for everyone.">
      {(control) => (
        <SelectField
          {...control}
          value={own ?? INHERIT}
          onValueChange={(v) => assign.mutate(v === INHERIT ? null : v)}
          options={[{ value: INHERIT, label: "Inherited" }, ...choices.map((p) => ({ value: p.id, label: p.name }))]}
          disabled={assign.isPending || profiles.isPending}
          className="sm:max-w-sm"
          data-testid="track-quality-profile-select"
        />
      )}
    </FormField>
  );
}

function ProfilePart({ trackId }: QualityPartProps) {
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: trackProfileKey(trackId), queryFn: () => qualityProfilesApi.track(trackId) });
  const [confirmAccept, setConfirmAccept] = useState(false);
  const done = (next: TrackQuality, message: string) => {
    queryClient.setQueryData(trackProfileKey(trackId), next);
    void queryClient.invalidateQueries({ queryKey: qualityKeys.track(trackId) });
    toast.success(message);
  };
  const accept = useMutation({
    mutationFn: (permanent: boolean) => qualityProfilesApi.acceptFallback(trackId, permanent),
    onSuccess: (next, permanent) => done(next, permanent ? "Accepted. Sonara stops looking for upgrades of this recording." : "No longer accepted permanently."),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the acceptance.")),
  });
  const approve = useMutation({
    mutationFn: () => qualityProfilesApi.approveFallback(trackId),
    onSuccess: (next) => done(next, "Approved as a temporary fallback. It stays watched for something better."),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t approve the fallback.")),
  });

  if (query.isPending) return <ListSkeleton rows={2} />;
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load the quality profile" onRetry={() => void query.refetch()} />;
  const data = query.data;
  const st = data.status;
  const limited = data.profile?.limited ?? [];
  const personal = data.personal;
  return (
    <div className="grid gap-3 rounded-xl border bg-card p-4" data-testid="track-quality-profile">
      <p className="text-sm">{sourceSentence(data.profile)}</p>
      {data.profile && (
        <>
          <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[auto_1fr]">
            <dt className="text-muted-foreground">Compliance</dt>
            <dd className="flex flex-wrap items-center gap-2">
              <ToneBadge tone={COMPLIANCE_TONES[data.compliance]}>{COMPLIANCE_LABELS[data.compliance]}</ToneBadge>
              {st.accepted_permanently && <ToneBadge tone="neutral">Accepted permanently</ToneBadge>}
              {data.needs_approval && <ToneBadge tone="warning">Waiting for approval</ToneBadge>}
              {st.dirty && <span className="text-xs text-muted-foreground">Being reassessed</span>}
            </dd>
            <dt className="text-muted-foreground">Current tier</dt>
            <dd>{tierText(data.tier)}</dd>
            <dt className="text-muted-foreground">Desired tier</dt>
            <dd>{tierText(data.desired)}</dd>
            {data.fallback_mode && (
              <>
                <dt className="text-muted-foreground">Fallbacks</dt>
                <dd>{FALLBACK_MODE_LABELS[data.fallback_mode].label}</dd>
              </>
            )}
            {st.accepted_permanently && st.accepted_at && (
              <>
                <dt className="text-muted-foreground">Accepted</dt>
                <dd>{formatDateTime(st.accepted_at)}</dd>
              </>
            )}
            {data.approval && (
              <>
                <dt className="text-muted-foreground">Fallback approved</dt>
                <dd>{formatDateTime(data.approval.at)}</dd>
              </>
            )}
          </dl>
          {data.reasons.length > 0 && (
            <ul className="grid gap-0.5 text-sm text-muted-foreground" aria-label="Reasons">
              {data.reasons.map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
          )}
          {!data.assessable && data.compliance === "not_assessable" && <p className="text-[0.8rem] text-muted-foreground">Not enough is known to judge this file. Analysis or verification fills that in; Sonara doesn’t guess.</p>}
          {limited.includes("replace_without_backup") && <p className="text-[0.8rem] text-muted-foreground">The profile asks to replace files without a backup, which is off on this server, so a backup is kept.</p>}
          <Dimensions dimensions={data.dimensions} />
        </>
      )}
      {personal?.profile && (
        <div className="grid gap-1 rounded-lg border px-3 py-2 text-sm" data-testid="track-quality-personal">
          <p>
            <span className="text-muted-foreground">Under your own profile “{personal.profile.name}”:</span> <ToneBadge tone={COMPLIANCE_TONES[personal.compliance]}>{COMPLIANCE_LABELS[personal.compliance]}</ToneBadge> {personal.tier && <span>{tierText(personal.tier)}</span>}
          </p>
          <p className="text-[0.8rem] text-muted-foreground">Only your view; shared files follow the shared profile.</p>
        </div>
      )}
      {(data.actions.accept || data.actions.undo_accept || data.actions.approve) && (
        <div className="flex flex-wrap gap-2">
          {data.actions.approve && (
            <Button size="sm" variant="outline" onClick={() => approve.mutate()} disabled={approve.isPending} data-testid="track-quality-approve">
              Approve temporary fallback
            </Button>
          )}
          {data.actions.accept && (
            <Button size="sm" variant="outline" onClick={() => setConfirmAccept(true)} disabled={accept.isPending} data-testid="track-quality-accept">
              Accept permanently
            </Button>
          )}
          {data.actions.undo_accept && (
            <Button size="sm" variant="outline" onClick={() => accept.mutate(false)} disabled={accept.isPending}>
              Undo permanent acceptance
            </Button>
          )}
        </div>
      )}
      {data.actions.assign && <AssignOwn data={data} />}
      <ConfirmDialog
        open={confirmAccept}
        onOpenChange={setConfirmAccept}
        title="Accept this file permanently?"
        description="It counts as good enough for everyone and Sonara stops looking for upgrades of this recording. No file is changed, and you can undo this."
        confirmLabel="Accept permanently"
        onConfirm={() => accept.mutateAsync(true)}
      />
    </div>
  );
}

export const Profile: QualityPart = { available: true, heading: "Quality profile", Component: ProfilePart };

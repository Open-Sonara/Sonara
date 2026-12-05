"use client";

/**
 * Sonara Quality (Phase 36), QP: how the library would classify under a profile's settings, before saving. The
 * server assesses a fixed sample and stores nothing; not assessable is its own count (Sonara doesn't guess).
 */
import { useMutation } from "@tanstack/react-query";
import { BarChart3 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { cleanSettings, COMPLIANCE_TONES, formatCount, previewLines, qualityProfilesApi, type QualityProfileSettings, TIER_KIND_LABELS } from "@/lib/quality/profiles";

export function ProfilePreview({ settings, disabled }: { settings: QualityProfileSettings; disabled?: boolean }) {
  const preview = useMutation({ mutationFn: () => qualityProfilesApi.preview(cleanSettings(settings)) });
  const data = preview.data;
  return (
    <section className="grid gap-3 rounded-xl border p-4" aria-labelledby="profile-preview-title" data-testid="profile-preview">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="grid gap-0.5">
          <h3 id="profile-preview-title" className="text-sm font-semibold">
            Preview on this library
          </h3>
          <p className="text-[0.8rem] text-muted-foreground text-pretty">How recordings would be classified with these settings. Nothing is saved or changed.</p>
        </div>
        <Button type="button" variant="outline" size="sm" onClick={() => preview.mutate()} disabled={disabled || preview.isPending} data-testid="profile-preview-run">
          <BarChart3 aria-hidden /> {preview.isPending ? "Classifying…" : data ? "Preview again" : "Preview"}
        </Button>
      </div>
      {preview.isError && (
        <p className="text-sm text-destructive" role="alert">
          {errorMessage(preview.error, "Couldn’t preview these settings.")}
        </p>
      )}
      {data && (
        <div className="grid gap-3" aria-live="polite">
          <p className="text-sm">
            {data.sampled === data.total
              ? `All ${formatCount(data.total)} available recordings.`
              : `A sample of ${formatCount(data.sampled)} of ${formatCount(data.total)} available recordings (the same ones each time).`}
          </p>
          {data.sampled === 0 ? (
            <p className="text-sm text-muted-foreground">There are no available recordings to classify yet.</p>
          ) : (
            <>
              <ul className="grid gap-1.5" aria-label="Compliance" data-testid="profile-preview-counts">
                {previewLines(data).map((line) => (
                  <li key={line.key} className="grid grid-cols-[minmax(0,10rem)_1fr_auto] items-center gap-3 text-sm">
                    <span className="truncate">
                      <ToneBadge tone={COMPLIANCE_TONES[line.key]}>{line.label}</ToneBadge>
                    </span>
                    <span className="h-2 overflow-hidden rounded-full bg-muted" aria-hidden>
                      <span className="block h-full rounded-full bg-primary/70" style={{ width: `${line.percent}%` }} />
                    </span>
                    <span className="tabular-nums text-muted-foreground">
                      {formatCount(line.count)} <span className="text-xs">({line.percent}%)</span>
                    </span>
                  </li>
                ))}
              </ul>
              {data.tiers.length > 0 && (
                <div className="grid gap-1">
                  <h4 className="text-xs font-medium text-muted-foreground">By tier</h4>
                  <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
                    {data.tiers.map((t) => (
                      <li key={t.key}>
                        {t.label} <span className="text-muted-foreground">({TIER_KIND_LABELS[t.kind].toLowerCase()})</span>: <span className="tabular-nums">{formatCount(t.count)}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {data.not_assessable > 0 && (
                <div className="grid gap-1">
                  <h4 className="text-xs font-medium text-muted-foreground">Why some can’t be assessed</h4>
                  <ul className="grid gap-0.5 text-sm">
                    {data.not_assessable_reasons.map((r) => (
                      <li key={r.code}>
                        <span className="tabular-nums">{formatCount(r.count)}</span>: {r.example}
                      </li>
                    ))}
                  </ul>
                  <p className="text-[0.8rem] text-muted-foreground">Analysis and verification fill these in; they’re never counted as passing or failing.</p>
                </div>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}

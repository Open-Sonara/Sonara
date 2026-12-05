"use client";

/**
 * Sonara Watch (Phase 37), WX: pieces the Watch center's pages share: the local-only notice (§53.50 #24), a release's
 * date at its precision with its confidence, the lifecycle badge, the effective policy with where each value comes
 * from, and the filter buttons.
 */
import { CloudOff } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { ACQUISITION_LABELS, MODE_LABELS, releaseDateText, releaseTypeLabel, settingNote } from "@/lib/collections/monitoring";
import { cn } from "@/lib/utils";
import { type CatalogState, intervalText, POLICY_ROWS, type WatchPolicy } from "@/lib/watch/center";
import { CONFIDENCE_LABELS, LIFECYCLE_LABELS, type Lifecycle, type ReleaseSummary } from "@/lib/watch/types";

/** Why nothing is checked on this server, in words. */
export function localOnlyReasons(catalog: CatalogState): string[] {
  const reasons: string[] = [];
  if (!catalog.monitoring_enabled) reasons.push("monitoring is turned off");
  if (catalog.requests_per_day <= 0) reasons.push("the daily catalog request budget is 0");
  if (catalog.providers.length === 0) reasons.push("no catalog provider that lists an artist’s releases is set up");
  return reasons;
}

/** The labelled state of a server that checks no catalog: what still works and what needs a provider. */
export function CatalogNotice({ catalog, className }: { catalog: CatalogState | null | undefined; className?: string }) {
  const user = useCurrentUser();
  if (!catalog?.local_only) return null;
  const canManage = hasPermission(user, "acquisition.manage") || hasPermission(user, "system.manage");
  const reasons = localOnlyReasons(catalog);
  return (
    <div role="status" className={cn("flex gap-3 rounded-xl border border-warning/40 bg-warning/10 px-3 py-2.5 text-sm", className)} data-testid="watch-local-only">
      <CloudOff className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div className="grid gap-1">
        <p className="font-medium">This server doesn’t check any music catalog</p>
        <p className="text-pretty text-muted-foreground">
          {reasons.length > 0 ? `Here ${reasons.join(", ")}. ` : ""}
          Watch shows your library and the catalog data Sonara already has. New releases, dates and availability need a catalog provider and monitoring turned on
          {canManage ? (
            <>
              {" "}
              in{" "}
              <Link href="/watch/settings" className="underline underline-offset-4">
                Watch settings
              </Link>
              .
            </>
          ) : (
            "; an administrator can turn them on."
          )}
        </p>
      </div>
    </div>
  );
}

/** "March 2027 · Unconfirmed": the date at the precision the catalog gives (never a day that wasn't given). */
export function releaseWhen(release: Pick<ReleaseSummary, "date" | "date_precision" | "date_confidence">): string {
  const precision = release.date_precision === "day" || release.date_precision === "month" || release.date_precision === "year" ? release.date_precision : null;
  const text = releaseDateText(release.date, precision);
  const confidence = release.date_confidence && release.date_confidence !== "official" && release.date_confidence !== "catalog" ? CONFIDENCE_LABELS[release.date_confidence] : null;
  return confidence ? `${text} · ${confidence}` : text;
}

const LIFECYCLE_TONES: Partial<Record<Lifecycle, Tone>> = {
  released: "good",
  available: "good",
  partially_released: "warning",
  delayed: "warning",
  cancelled: "bad",
  withdrawn: "bad",
  unavailable: "bad",
};

export function LifecycleBadge({ lifecycle }: { lifecycle: Lifecycle }) {
  return <ToneBadge tone={LIFECYCLE_TONES[lifecycle] ?? "neutral"}>{LIFECYCLE_LABELS[lifecycle] ?? lifecycle}</ToneBadge>;
}

function policyValue(key: (typeof POLICY_ROWS)[number]["key"], value: unknown): string {
  switch (key) {
    case "mode":
      return MODE_LABELS[value as keyof typeof MODE_LABELS] ?? String(value);
    case "release_types":
      return Array.isArray(value) && value.length > 0 ? value.map((t) => releaseTypeLabel(String(t))).join(", ") : "All types";
    case "acquisition_mode":
      return ACQUISITION_LABELS[value as keyof typeof ACQUISITION_LABELS] ?? String(value);
    case "notify":
      return value ? "On" : "Off";
    case "refresh_interval_hours":
      return typeof value === "number" ? intervalText(value) : String(value);
  }
}

/** The effective monitoring policy: each value, where it comes from and the limit that lowered it. */
export function PolicyList({ policy, profileName, testId }: { policy: WatchPolicy; profileName?: string | null; testId?: string }) {
  const rows = POLICY_ROWS.filter((r) => policy[r.key] !== undefined);
  if (rows.length === 0) return null;
  return (
    <dl className="grid gap-x-4 gap-y-1.5 text-sm sm:grid-cols-[max-content_1fr]" data-testid={testId}>
      {rows.map(({ key, label }) => {
        const setting = policy[key];
        if (!setting) return null;
        return (
          <div key={key} className="contents">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="grid gap-0.5">
              <span className="font-medium">{policyValue(key, setting.value)}</span>
              <span className={cn("text-xs", setting.limited ? "text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning" : "text-muted-foreground")}>{settingNote(setting, profileName)}</span>
            </dd>
          </div>
        );
      })}
    </dl>
  );
}

/** A row of buttons choosing one filter (pressed state for assistive technology). */
export function FilterButtons<T extends string>({ value, onChange, options, label }: { value: T; onChange: (v: T) => void; options: readonly { value: T; label: string }[]; label: string }) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap gap-1">
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          aria-pressed={value === o.value}
          onClick={() => onChange(o.value)}
          className={cn(
            "h-8 rounded-lg px-3 text-sm font-medium outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
            value === o.value ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
          )}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

/** A page's heading with its intro (the Watch shell has the page title). */
export function CenterIntro({ title, description, extra }: { title: string; description: ReactNode; extra?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div className="grid max-w-2xl gap-1">
        <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
        <p className="text-sm text-pretty text-muted-foreground">{description}</p>
      </div>
      {extra}
    </div>
  );
}

"use client";

import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, CircleSlash, Info, XCircle } from "lucide-react";
import type { ReactNode } from "react";
import { RadioGroup as RadioGroupPrimitive } from "radix-ui";
import { ToneBadge } from "@/components/ui/tone-badge";
import { storageApi, storageKeys } from "@/lib/storage/api";
import {
  STEP_STATUS_LABELS,
  capabilityLabel,
  formatDurationMs,
  healthSummary,
  quotaUsage,
  stepStatus,
  testReportSummary,
} from "@/lib/storage/location-display";
import type { LocationHealth, TestReport } from "@/lib/storage/types";
import { cn } from "@/lib/utils";

/** The flavors the server offers (S3 services, this server, module adapters); cached for the session. */
export function useStorageFlavors() {
  return useQuery({ queryKey: storageKeys.flavors, queryFn: storageApi.flavors, staleTime: 300_000 });
}

/** A short boxed message in one of three tones. */
export function StorageNotice({ tone, title, children, testId, className }: { tone: "info" | "warning" | "bad"; title?: ReactNode; children?: ReactNode; testId?: string; className?: string }) {
  const Icon = tone === "info" ? Info : AlertTriangle;
  return (
    <div
      role={tone === "bad" ? "alert" : "status"}
      data-testid={testId}
      className={cn(
        "flex min-w-0 items-start gap-2 rounded-xl border p-3 text-sm",
        tone === "info" ? "bg-muted/40" : tone === "warning" ? "border-warning/40 bg-warning/10" : "border-destructive/40 bg-destructive/5",
        className,
      )}
    >
      <Icon className={cn("mt-0.5 size-4 shrink-0", tone === "info" ? "text-muted-foreground" : tone === "warning" ? "text-warning" : "text-destructive")} aria-hidden />
      <div className="grid min-w-0 gap-1 break-words">
        {title && <p className="font-medium">{title}</p>}
        {children && <div className={cn(title && "text-muted-foreground")}>{children}</div>}
      </div>
    </div>
  );
}

/** Health as a badge, with the error and since when on the line after it. */
export function HealthChip({ health, showDetail = true, testId }: { health: LocationHealth; showDetail?: boolean; testId?: string }) {
  const s = healthSummary(health);
  return (
    <span className="inline-flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5" data-testid={testId}>
      <ToneBadge tone={s.tone}>{s.label}</ToneBadge>
      {showDetail && s.detail && <span className="min-w-0 text-xs break-words text-muted-foreground">{s.detail}</span>}
    </span>
  );
}

/** Used space against the quota: a bar when there's a quota, and the numbers in words. */
export function UsageBar({ used, quota, className }: { used: number | null; quota: number | null; className?: string }) {
  const u = quotaUsage(used, quota);
  return (
    <div className={cn("grid min-w-0 gap-1", className)} data-testid="location-usage">
      {u.fraction !== null && (
        <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted" aria-hidden>
          <div className={cn("h-full rounded-full", u.over ? "bg-destructive" : u.fraction > 0.9 ? "bg-warning" : "bg-chart")} style={{ width: `${Math.max(u.fraction * 100, used ? 1 : 0)}%` }} />
        </div>
      )}
      <span className={cn("text-xs tabular-nums", u.over ? "text-destructive" : "text-muted-foreground")}>
        {u.text}
        {u.over && " · over quota"}
      </span>
    </div>
  );
}

/** A label and its value, as one row of a definition list. */
export function Fact({ label, children, testId }: { label: string; children: ReactNode; testId?: string }) {
  return (
    <div className="grid min-w-0 content-start gap-0.5" data-testid={testId}>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="min-w-0 text-sm break-words">{children}</dd>
    </div>
  );
}

const STEP_ICONS = { passed: CheckCircle2, failed: XCircle, skipped: CircleSlash } as const;

/** A connection test: one sentence, then each step with its result, time and detail; capabilities, problems, warnings. */
export function TestReportView({ report, testId = "test-report" }: { report: TestReport; testId?: string }) {
  const capabilities = Object.entries(report.capabilities).filter((e): e is [string, boolean] => typeof e[1] === "boolean");
  return (
    <div className="grid min-w-0 gap-3" data-testid={testId} data-ok={report.ok ? "true" : "false"}>
      <p className={cn("flex items-start gap-2 text-sm font-medium", report.ok ? "text-foreground" : "text-destructive")} role="status" data-testid="test-summary">
        {report.ok ? <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" aria-hidden /> : <XCircle className="mt-0.5 size-4 shrink-0" aria-hidden />}
        <span className="min-w-0 break-words">{testReportSummary(report)}</span>
      </p>
      {report.steps.length > 0 && (
        <ol className="grid gap-1.5" aria-label="Test steps">
          {report.steps.map((step) => {
            const status = stepStatus(step);
            const Icon = STEP_ICONS[status];
            return (
              <li key={step.key} className="flex min-w-0 items-start gap-2 rounded-lg border bg-background/40 px-3 py-2" data-testid="test-step" data-status={status}>
                <Icon className={cn("mt-0.5 size-4 shrink-0", status === "passed" ? "text-success" : status === "failed" ? "text-destructive" : "text-muted-foreground")} aria-hidden />
                <div className="grid min-w-0 flex-1 gap-0.5">
                  <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-3">
                    <span className="text-sm font-medium">
                      {step.label}
                      <span className="sr-only">: {STEP_STATUS_LABELS[status]}</span>
                    </span>
                    {step.duration_ms != null && <span className="text-xs tabular-nums text-muted-foreground">{formatDurationMs(step.duration_ms)}</span>}
                  </div>
                  {step.detail && <span className={cn("text-xs break-words", status === "failed" ? "text-destructive" : "text-muted-foreground")}>{step.detail}</span>}
                </div>
              </li>
            );
          })}
        </ol>
      )}
      {report.problems.length > 0 && (
        <StorageNotice tone="bad" title="Problems" testId="test-problems">
          <ul className="grid list-disc gap-0.5 pl-4">
            {report.problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </StorageNotice>
      )}
      {report.warnings.length > 0 && (
        <StorageNotice tone="warning" title="Warnings" testId="test-warnings">
          <ul className="grid list-disc gap-0.5 pl-4">
            {report.warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </StorageNotice>
      )}
      {capabilities.length > 0 && (
        <div className="grid gap-1.5">
          <p className="text-xs font-medium text-muted-foreground">Detected capabilities</p>
          <ul className="flex flex-wrap gap-1.5" aria-label="Detected capabilities">
            {capabilities.map(([key, supported]) => (
              <li key={key}>
                <ToneBadge tone={supported ? "good" : "neutral"}>
                  {capabilityLabel(key)}
                  <span className="sr-only">: {supported ? "yes" : "no"}</span>
                  {!supported && <span aria-hidden>&nbsp;· no</span>}
                </ToneBadge>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/** A segmented choice made of radio buttons (7/30/90 days, filters). */
export function Segmented<T extends string | number>({
  label,
  value,
  options,
  onChange,
  testId,
}: {
  label: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (value: T) => void;
  testId?: string;
}) {
  // Radix handles the arrow keys and the single tab stop of a radio group.
  return (
    <RadioGroupPrimitive.Root
      aria-label={label}
      value={String(value)}
      onValueChange={(v) => {
        const match = options.find((o) => String(o.value) === v);
        if (match) onChange(match.value);
      }}
      orientation="horizontal"
      className="inline-flex w-fit max-w-full flex-wrap rounded-lg bg-muted p-[3px]"
      data-testid={testId}
    >
      {options.map((o) => (
        <RadioGroupPrimitive.Item
          key={String(o.value)}
          value={String(o.value)}
          className="h-7 rounded-md px-3 text-sm font-medium text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring data-[state=checked]:bg-background data-[state=checked]:text-foreground data-[state=checked]:shadow-sm"
        >
          {o.label}
        </RadioGroupPrimitive.Item>
      ))}
    </RadioGroupPrimitive.Root>
  );
}

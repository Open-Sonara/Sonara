"use client";

/**
 * Sonara Time Machine (Phase 41), W2: Historical Rewind (`/time-machine/rewind`): Rewind's report for any period Time
 * Machine can name (a year, a season, dates, an era, a chapter, years ago…), read the way Time Machine reads your
 * history. Generating shows it without keeping it; saving keeps it as a new report (never overwriting another). Long
 * periods are built by a job. Your saved reports are listed below.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Rewind, Save } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { retryUnlessDisabled } from "@/lib/timemachine/api";
import { countLabel, formatDay } from "@/lib/timemachine/format";
import { historicalRewindApi, historicalRewindKeys, isJobAnswer, jobReport, jobReportId, LABEL_MAX, reportTitle, type HistoricalReport } from "@/lib/timemachine/rewind";
import { formatDate } from "@/lib/utils/format";
import { PeriodPicker } from "../shared/period-picker";
import { LoadError, SectionHeading, useJobSettled } from "../w2/common";
import { ReportView } from "./report-view";

function SaveForm({ period, report, jobId }: { period: string; report: HistoricalReport; jobId: string | null }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const [label, setLabel] = useState(report.historical?.title ?? "");
  const [error, setError] = useState<string | null>(null);
  const [saveJob, setSaveJob] = useState<string | null>(null);
  const done = (id: string) => {
    void queryClient.invalidateQueries({ queryKey: historicalRewindKeys.list() });
    toast.success("Saved", { action: { label: "Open", onClick: () => router.push(`/time-machine/rewind/${id}`) } });
  };
  const save = useMutation({
    mutationFn: () => historicalRewindApi.save({ period, label: label.trim() || undefined, job_id: jobId ?? undefined }),
    onSuccess: (answer) => {
      if (isJobAnswer(answer)) setSaveJob(answer.job.id);
      else if (answer.id) done(answer.id);
    },
    onError: (e) => setError(isApiError(e) ? (e.fieldErrors.label ?? errorMessage(e)) : errorMessage(e, "Couldn’t save it.")),
  });
  useJobSettled(saveJob, (job) => {
    setSaveJob(null);
    const id = jobReportId(job.result);
    if (job.status === "completed" && id) done(id);
    else toast.error(job.error || "Couldn’t save it.");
  });
  if (!report.available) return null;
  return (
    <form
      noValidate
      className="flex flex-wrap items-end gap-2 rounded-xl border bg-card p-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (label.trim().length > LABEL_MAX) return setError(`Use at most ${LABEL_MAX} characters.`);
        setError(null);
        save.mutate();
      }}
    >
      <FormField label="Name" error={error} className="w-full sm:w-80" hint="Saving keeps this report as it is now; it’s never replaced unless you choose to.">
        {(control) => <Input {...control} value={label} onChange={(e) => setLabel(e.target.value)} maxLength={LABEL_MAX + 20} data-testid="timemachine-rewind-label" />}
      </FormField>
      <Button type="submit" disabled={save.isPending || Boolean(saveJob)} data-testid="timemachine-rewind-save">
        <Save aria-hidden /> {save.isPending || saveJob ? "Saving…" : "Save this Rewind"}
      </Button>
    </form>
  );
}

function Saved() {
  const list = useQuery({ queryKey: historicalRewindKeys.list(), queryFn: () => historicalRewindApi.list(), retry: retryUnlessDisabled });
  return (
    <section className="grid min-w-0 gap-3" aria-labelledby="tm-rewind-saved" data-testid="timemachine-rewind-saved">
      <h3 id="tm-rewind-saved" className="text-base font-semibold tracking-tight">
        Saved reports
      </h3>
      {list.isPending ? (
        <ListSkeleton rows={3} />
      ) : list.isError ? (
        <LoadError error={list.error} title="Couldn’t load your saved reports" onRetry={() => void list.refetch()} />
      ) : list.data.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">None yet. Generate a Rewind above and save it.</p>
      ) : (
        <ul className="grid min-w-0 gap-1">
          {list.data.items.map((r) => (
            <li key={r.id} className="grid min-w-0 gap-0.5 rounded-lg px-2 py-1.5 hover:bg-accent/40">
              <span className="flex min-w-0 flex-wrap items-center gap-2">
                <Link href={`/time-machine/rewind/${r.id}`} className="truncate text-sm font-medium underline-offset-4 hover:underline" data-testid="timemachine-rewind-saved-link">
                  {r.label}
                </Link>
                {r.stale && <ToneBadge tone="warning">History changed since</ToneBadge>}
                {r.counted_before && <ToneBadge tone="neutral">Counted before {r.counted_before}</ToneBadge>}
              </span>
              <span className="text-xs text-muted-foreground">
                {formatDay(r.first_day)} to {formatDay(r.last_day)} · {r.plays === null || r.minutes === null ? "counted again when you open it, because history was deleted" : `${countLabel(r.plays, "play")} · ${countLabel(r.minutes, "minute")}`} · saved {formatDate(r.created_at)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function HistoricalRewind() {
  // a link from the Timeline names the period (`?period=`): it's chosen, ready to show
  const linked = useSearchParams().get("period");
  const [period, setPeriod] = useState<string | null>(() => linked);
  const [asked, setAsked] = useState<string | null>(null);
  const [report, setReport] = useState<HistoricalReport | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [fromJob, setFromJob] = useState<string | null>(null);
  const generate = useMutation({
    mutationFn: (spec: string) => historicalRewindApi.generate(spec),
    onMutate: (spec) => {
      setAsked(spec);
      setReport(null);
      setFromJob(null);
    },
    onSuccess: (answer) => {
      if (isJobAnswer(answer)) setJobId(answer.job.id);
      else setReport(answer);
    },
  });
  const job = useJobSettled(jobId, (settled) => {
    setJobId(null);
    const built = jobReport(settled.result);
    if (settled.status === "completed" && built) {
      setReport(built);
      setFromJob(settled.id);
    } else toast.error(settled.error || "Couldn’t build this Rewind.");
  });
  const busy = generate.isPending || Boolean(jobId);
  return (
    <div className="grid min-w-0 gap-6" data-testid="timemachine-rewind">
      <SectionHeading title="Historical Rewind" description="A Rewind for any period, up to ten years: a year, a season, dates you choose, a listening era or life chapter. It reads your history the way Time Machine does, and says how much of the period Sonara knows." />
      <form
        className="grid min-w-0 gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (period) generate.mutate(period);
        }}
      >
        <PeriodPicker value={period} onChange={setPeriod} label="Period" />
        <Button type="submit" className="justify-self-start" disabled={!period || busy} data-testid="timemachine-rewind-generate">
          <Rewind aria-hidden /> {busy ? "Building…" : "Show the Rewind"}
        </Button>
      </form>
      {generate.isError && <LoadError error={generate.error} title="Couldn’t build this Rewind" />}
      {jobId && (
        <LoadingRegion label="Building the Rewind">
          <p className="text-sm text-muted-foreground" data-testid="timemachine-rewind-job">
            This period is long, so it’s being built in the background{job.data?.status === "running" ? " now" : ""}. It shows here when it’s ready.
          </p>
        </LoadingRegion>
      )}
      {generate.isPending && <ListSkeleton rows={4} />}
      {report && asked && (
        <section className="grid min-w-0 gap-4" aria-labelledby="tm-rewind-title">
          <h3 id="tm-rewind-title" className="text-xl font-semibold tracking-tight">
            {reportTitle(report)}
          </h3>
          <SaveForm key={asked} period={asked} report={report} jobId={fromJob} />
          <ReportView report={report} />
        </section>
      )}
      {!report && !busy && !generate.isError && <EmptyState icon={Rewind} title="Choose a period" description="Then show its Rewind. Nothing is kept until you save it." />}
      <Saved />
    </div>
  );
}


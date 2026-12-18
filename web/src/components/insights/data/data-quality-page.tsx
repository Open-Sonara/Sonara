"use client";

/**
 * Sonara Insights (Phase 43), `/insights/settings/data`: whether one's own numbers are right (what the checks found, look
 * again, count everything again) and what is known about the plays they are made from, month by month. Nothing here takes a
 * play out of the history: what looks wrong is listed, and the person decides.
 */
import { CircleAlert, CircleCheck, CircleDashed, Wrench } from "lucide-react";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useGuestDemo } from "@/lib/auth/use-demo";
import { insightsOff } from "@/lib/insights/api";
import { INSIGHTS_SETTINGS, insightsPageBuilt } from "@/lib/insights/nav";
import type { InsightsJob } from "@/lib/insights/types";
import { checksText, foundHref, foundParts, knownByMonth, knownData, sortedChecks, telling } from "@/lib/insights/w3/data";
import { useNumbersJob, useStartedJob, useYourData } from "@/lib/insights/w3/hooks";
import type { NumbersCheck, YourData } from "@/lib/insights/w3/types";
import { plural } from "@/lib/insights/w3/words";
import { formatDay } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import { LineChart, Progress } from "../charts";
import { InsightsOff } from "../parts";
import { BackLink, Facts, PageBody, Part, Quiet, TextLink } from "../w3/parts";
import { useAddressChoice } from "../w3/use-details";

export function DataQuality() {
  const query = useYourData();
  const off = insightsOff(query.error);
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid="insights-data">
      <BackLink href={INSIGHTS_SETTINGS}>Settings</BackLink>
      <PageIntro title="Data quality" description="Whether your numbers are right, and how much is known about the plays they are made from. Only you see this." />
      {off ? (
        <InsightsOff by={off} />
      ) : (
        <PageBody<YourData> query={query} title="the data quality">
          {(data) => (
            <>
              <Checks data={data} />
              <Known data={data} />
              <Rests data={data} />
            </>
          )}
        </PageBody>
      )}
    </div>
  );
}

// --- are the numbers right? -----------------------------------------------------------------------------------------------------

/** How far the job is, and once it has ended, what came of it. */
function JobLine({ job }: { job: InsightsJob | null | undefined }) {
  if (!job) return null;
  const { events, changed } = job.result as { events?: number; changed?: number };
  const text =
    job.status === "failed"
      ? `${job.label} didn’t work. ${job.error ?? "Try it again later."}`
      : job.status === "cancelled"
        ? `${job.label} was stopped.`
        : job.status === "completed"
          ? job.kind === "recount" && events !== undefined
            ? `${plural(events, "play")} were looked at again${changed ? `, and ${plural(changed, "play")} count differently now` : ". Nothing counts differently"}. The months are added up again in the background.`
            : "Your numbers were checked just now."
          : job.status === "running"
            ? `${job.label}${job.percent !== null ? `: ${Math.round(job.percent)}%` : "…"}`
            : `${job.label} starts in a moment.`;
  return <span className={cn(job.status === "failed" && "text-destructive")}>{text}</span>;
}

const STATES: Record<NumbersCheck["state"], { label: string; tone: Tone; icon: typeof CircleCheck; color: string }> = {
  found: { label: "Have a look", tone: "warning", icon: CircleAlert, color: "text-warning" },
  repaired: { label: "Put right", tone: "neutral", icon: Wrench, color: "text-muted-foreground" },
  unchecked: { label: "Not checked yet", tone: "neutral", icon: CircleDashed, color: "text-muted-foreground" },
  good: { label: "Fine", tone: "good", icon: CircleCheck, color: "text-success" },
};

/** So many are named; the rest is counted. */
const NAMED = 6;

function CheckRow({ check }: { check: NumbersCheck }) {
  const { label, tone, icon: Icon, color } = STATES[check.state];
  const parts = check.state === "found" || check.state === "repaired" ? foundParts(check) : [];
  const more = parts.length - NAMED;
  const href = check.state === "found" && insightsPageBuilt("history") ? foundHref(check) : null;
  return (
    <li className="flex min-w-0 items-start gap-3 py-3 text-sm" data-testid={`numbers-${check.key}`} data-state={check.state}>
      <Icon className={cn("mt-0.5 size-4 shrink-0", color)} aria-hidden />
      <div className="grid min-w-0 flex-1 gap-1">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <h4 className="min-w-0 font-medium break-words">{check.label}</h4>
          <ToneBadge tone={tone}>{label}</ToneBadge>
        </div>
        {check.text && <p className="max-w-2xl text-pretty">{check.text}</p>}
        {parts.length > 0 && (
          <ul className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted-foreground tabular-nums">
            {parts.slice(0, NAMED).map((p) => (
              <li key={p}>{p}</li>
            ))}
            {more > 0 && <li>and {more} more</li>}
          </ul>
        )}
        <p className="max-w-2xl text-xs text-pretty text-muted-foreground">{check.means}</p>
        {check.state === "found" && check.found_at && <p className="text-xs text-muted-foreground">First found {formatDateTime(check.found_at)}</p>}
        {href && (
          <p>
            <TextLink href={href} label={`Look at these plays: ${check.label}`}>
              Look at these plays
            </TextLink>
          </p>
        )}
      </div>
    </li>
  );
}

function Checks({ data }: { data: YourData }) {
  const guest = useGuestDemo() !== null;
  const [asked, setAsked] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const verdict = useRef<HTMLParagraphElement>(null);
  const started = useStartedJob(asked).data;
  const check = useNumbersJob("check");
  const recalculate = useNumbersJob("recalculate");
  const job = started ?? data.job;
  const busy = data.job !== null || check.isPending || recalculate.isPending;
  const openConfirm = () => {
    recalculate.reset();
    setConfirming(true);
  };
  return (
    <Part
      title="Are the numbers right?"
      testId="data-checks"
      description="Checked by themselves once a week. Nothing is ever taken out of your history here."
      actions={
        guest ? undefined : (
          <>
            <Button
              variant="outline"
              size="sm"
              disabled={busy}
              data-testid="data-check"
              onClick={() => check.mutate(undefined, { onSuccess: (done) => setAsked(done.job.id), onError: (error) => toast.error(errorMessage(error, "Couldn’t start the check.")) })}
            >
              Check now
            </Button>
            <Button ref={button} variant="outline" size="sm" disabled={busy} onClick={openConfirm} data-testid="data-recalculate">
              Recalculate
            </Button>
          </>
        )
      }
    >
      <div className="grid gap-0.5 text-sm">
        <p ref={verdict} tabIndex={-1} className="font-medium outline-none" data-testid="data-verdict">
          {checksText(data.checks)}
        </p>
        <p className="text-muted-foreground" role="status">
          {job ? <JobLine job={job} /> : data.checked_at ? `Last checked ${formatDateTime(data.checked_at)}` : ""}
        </p>
      </div>
      <ul className="min-w-0 divide-y rounded-2xl border bg-card px-4 md:px-5" aria-label="What was checked">
        {sortedChecks(data.checks).map((c) => (
          <CheckRow key={c.key} check={c} />
        ))}
      </ul>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Count all your plays again?"
        description="Each play in Sonara is judged again by today’s rules for what counts as a play, and every month is added up anew. Numbers can change if the rules have changed since. Your history stays as it is, and plays that are only kept as sums stay as they were counted."
        confirmLabel="Recalculate"
        onCloseAutoFocus={(event) => {
          // While it counts, the button can't be used: the line that says how far it is comes next
          event.preventDefault();
          (recalculate.isSuccess ? verdict : button).current?.focus();
        }}
        onConfirm={async () => {
          try {
            setAsked((await recalculate.mutateAsync()).job.id);
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t start counting again."));
            throw error;
          }
        }}
      />
    </Part>
  );
}

// --- what is known about the plays -----------------------------------------------------------------------------------------------

function Known({ data }: { data: YourData }) {
  const { total, fields } = data.coverage;
  const first = telling(fields)?.key ?? "";
  const [key, setKey] = useAddressChoice("field", [first, ...fields.map((f) => f.key).filter((k) => k !== first)]);
  const field = fields.find((f) => f.key === key);
  return (
    <Part
      title="What is known about your plays"
      testId="data-known"
      description={total > 0 && `Of ${plural(total, "started play")}. What an app or an import didn’t say isn’t guessed, so some numbers rest on fewer plays.`}
    >
      {total === 0 || !field ? (
        <Quiet>You haven’t played anything yet. Once you have, this says how much is known about it.</Quiet>
      ) : (
        <>
          <Progress headingLevel={4} title="Plays where it is known" data={knownData(fields)} onSelect={({ point }) => setKey(point.key)} />
          {field.months.filter((m) => m.total > 0).length > 1 ? (
            <LineChart
              headingLevel={4}
              title={`Known by month: ${field.label.toLowerCase()}`}
              data={knownByMonth(field)}
              height={220}
              testId="data-months"
              actions={<SelectField aria-label="What is known" className="h-8 w-auto max-w-56" value={field.key} onValueChange={setKey} options={fields.map((f) => ({ value: f.key, label: f.label }))} />}
            />
          ) : (
            <Quiet>Month by month it is shown once there are plays in two months.</Quiet>
          )}
        </>
      )}
    </Part>
  );
}

// --- what they rest on ---------------------------------------------------------------------------------------------------------------

function Rests({ data }: { data: YourData }) {
  const { summarized_before: summed, details_before: thinned } = data.kept;
  return (
    <Part title="What the numbers rest on" testId="data-rests">
      <Facts
        label="What the numbers rest on"
        items={[
          { key: "plays", label: "Single plays", value: summed ? `Since ${formatDay(summed)}` : "All kept", note: summed ? "Earlier plays are only there as sums for each day, hour, device and recording." : undefined },
          { key: "details", label: "Devices, pauses and jumps", value: thinned ? `Since ${formatDay(thinned)}` : "All kept", note: thinned ? "Of earlier plays they are no longer kept." : undefined },
          { key: "timezone", label: "Days are counted in", value: data.timezone, href: "/settings/profile#time-zone" },
          { key: "version", label: "Calculation version", value: String(data.calculation_version), note: "A new version means that Sonara counts something differently than before." },
        ]}
      />
    </Part>
  );
}

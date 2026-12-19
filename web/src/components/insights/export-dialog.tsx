"use client";

/**
 * Sonara Insights (Phase 43, 58.42): one dialog to save anything of Insights as a file: an answer, a report, a comparison,
 * your history. It says what will be in the file, and gives it when it's there.
 *
 *     <ExportDialog ask={{ kind: "query", query }} result={answer.result} chart={{ type: "bar" }} name="Top artists" onClose={close} />
 *     <ExportDialog ask={{ kind: "history", period }} name="Listening history" onClose={close} />
 *     <ExportDialog ask={{ kind: "report", run_id: run.id }} name={run.title} people onClose={close} />
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Download, Loader2 } from "lucide-react";
import Link from "next/link";
import { type ComponentProps, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { retryInsights } from "@/lib/insights/api";
import type { ChartType } from "@/lib/insights/chart";
import { insightsKeys } from "@/lib/insights/keys";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { periodText, samePeriod } from "@/lib/insights/period";
import type { InsightsResult, Period } from "@/lib/insights/types";
import { useDataset } from "@/lib/insights/use-insights";
import { exportsApi } from "@/lib/insights/w4/api";
import type { ExportAsk, ExportFile, ExportFormat, ModuleExportFormat } from "@/lib/insights/w4/types";
import { useOpener } from "@/components/ui/use-focus-return";
import { formatCount } from "@/lib/stats/stats";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { PeriodPicker } from "./toolbar";

type Ask = Pick<ExportAsk, "kind" | "period" | "query" | "run_id" | "dashboard_id" | "widget" | "compare">;

export const FORMAT_LABELS: Record<ExportFormat, string> = { csv: "Table (CSV)", json: "JSON", jsonl: "JSON Lines", png: "Picture (PNG)", svg: "Picture (SVG)", pdf: "Document (PDF)", module: "From a module" };

const WHAT: Record<Exclude<ExportFormat, "module">, string> = {
  csv: "For a spreadsheet: one line for each row, with numbers as plain numbers.",
  json: "For programs: everything Sonara knows about these numbers.",
  jsonl: "For programs: one line of JSON for each row.",
  png: "The chart as you see it here, as a picture.",
  svg: "The chart as a drawing that stays sharp at any size.",
  pdf: "To read and print.",
};

const PLAYS = { csv: "For a spreadsheet: one line for each play.", json: "For programs: all plays in one piece.", jsonl: "For programs: one line of JSON for each play." };

/** The formats there are for what is saved (docs/API.md, "Exports"). */
export function formatsFor(ask: Ask, chart: boolean): Exclude<ExportFormat, "module">[] {
  if (ask.kind === "history") return ["csv", "json", "jsonl"];
  const one = ask.kind === "query" || (ask.kind === "report" && Boolean(ask.widget));
  return ["csv", ...(one && chart ? (["png", "svg"] as const) : []), "pdf", "json", "jsonl"];
}

/** Whether an answer is about other people of this server: by person, or by whose device. */
const aboutPeople = (result: InsightsResult | undefined) => Boolean(result?.columns.some((c) => c.entity === "account" || c.entity === "listener_device"));

export function isWorking(file: Pick<ExportFile, "status">): boolean {
  return file.status === "queued" || file.status === "running";
}

export function ExportDialog({
  ask,
  result,
  chart,
  name,
  people = aboutPeople(result),
  onClose,
}: {
  ask: Ask;
  /** The answer it's about, to say what is in it. */
  result?: InsightsResult;
  /** How it's drawn; without it, there are no pictures. */
  chart?: { type: ChartType; metric?: string };
  name: string;
  /** Whether other people are named in it; then their names can be left out. */
  people?: boolean;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const id = useId();
  const back = useOpener();
  const formats = formatsFor(ask, chart !== undefined);
  const modules = useQuery({ queryKey: [...insightsKeys.exports, "formats"], queryFn: exportsApi.formats, staleTime: 5 * 60_000, retry: retryInsights, enabled: ask.kind === "query" });
  const offered = modules.data?.items ?? [];
  const [format, setFormat] = useState<string>(formats[0]);
  const [names, setNames] = useState(false);
  const [period, setPeriod] = useState<Period>(ask.period ?? { preset: "lifetime" });
  const own = offered.find((m) => moduleKey(m) === format);
  const make = useMutation({
    mutationFn: () => {
      const kind: ExportFormat = own ? "module" : (format as ExportFormat);
      const drawn = kind === "png" || kind === "svg" || kind === "pdf";
      return exportsApi.create({
        ...ask,
        ...(ask.kind === "history" ? { period } : {}),
        format: kind,
        title: (ask.kind === "history" && !samePeriod(period, { preset: "lifetime" }) ? `${name}, ${periodText(period)}` : name).slice(0, 120),
        names,
        ...(own ? { module: { module_id: own.module_id, key: own.key } } : {}),
        ...(chart && drawn ? { chart: { type: chart.type, ...(chart.metric ? { metric: chart.metric } : {}), dark: false } } : {}),
      });
    },
    onSuccess: (file) => {
      client.setQueryData([...insightsKeys.exports, "file", file.id], file);
      void client.invalidateQueries({ queryKey: [...insightsKeys.exports, "list"] });
    },
  });
  const made = make.data;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-md" onCloseAutoFocus={back} data-testid="export-dialog">
        <DialogHeader className="min-w-0">
          <DialogTitle>Save as a file</DialogTitle>
          <DialogDescription className="break-words" dir="auto">
            {name}
          </DialogDescription>
        </DialogHeader>
        {made ? (
          <Made first={made} onClose={onClose} />
        ) : (
          <form
            className="grid gap-4"
            onSubmit={(e) => {
              e.preventDefault();
              e.stopPropagation();
              make.mutate();
            }}
          >
            {ask.kind === "history" && (
              <div className="grid gap-1.5">
                <span className="text-sm font-medium" aria-hidden>
                  Which plays
                </span>
                <PeriodPicker period={period} onChange={setPeriod} className="sm:w-full" />
              </div>
            )}
            <fieldset className="grid gap-2">
              <legend className="mb-2 text-sm font-medium">Kind of file</legend>
              <RadioGroup value={format} onValueChange={setFormat} className="grid gap-1" aria-label="Kind of file">
                {formats.map((f) => (
                  <Choice key={f} id={`${id}-${f}`} value={f} label={FORMAT_LABELS[f]} text={ask.kind === "history" ? PLAYS[f as keyof typeof PLAYS] : WHAT[f]} />
                ))}
                {offered.map((m) => (
                  <Choice key={moduleKey(m)} id={`${id}-${moduleKey(m)}`} value={moduleKey(m)} label={m.label} text={people ? "This is about other people on this server, so a module doesn’t get it." : m.allowed ? `${m.description ?? ""} Made by ${m.module_name}, which gets this table.`.trim() : `Turn it on under “What modules add” first (${m.module_name}).`} disabled={!m.allowed || people} />
                ))}
              </RadioGroup>
            </fieldset>
            <Contents ask={ask} result={result} />
            {people && (
              <SwitchRow
                className="py-0"
                title="Names of other people"
                description={names ? "The file says who they are." : "They are Person 1, Person 2 and so on."}
                control={(c) => <Switch {...c} checked={names} onCheckedChange={setNames} />}
              />
            )}
            {make.isError && (
              <p role="alert" className="text-sm text-destructive">
                {errorMessage(make.error, "Couldn’t make the file.")}
              </p>
            )}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={onClose}>
                Cancel
              </Button>
              <Button type="submit" disabled={make.isPending} data-testid="export-make">
                {make.isPending ? "Making it…" : "Make the file"}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

const moduleKey = (m: ModuleExportFormat) => `module:${m.module_id}:${m.key}`;

function Choice({ id, value, label, text, disabled }: { id: string; value: string; label: string; text: string; disabled?: boolean }) {
  return (
    <div className="flex items-start gap-2.5 rounded-lg px-1 py-1.5">
      <RadioGroupItem id={id} value={value} disabled={disabled} className="mt-0.5" aria-describedby={`${id}-text`} />
      <div className="grid min-w-0 gap-0.5">
        <Label htmlFor={id} className="text-sm font-medium">
          {label}
        </Label>
        <p id={`${id}-text`} className="text-xs text-pretty text-muted-foreground">
          {text}
        </p>
      </div>
    </div>
  );
}

/** What will be in it, in a sentence. */
function Contents({ ask, result }: { ask: Ask; result?: InsightsResult }) {
  const timeless = useDataset(ask.query?.dataset ?? "")?.timeless ?? false;
  const rows = result ? result.rows.length + result.other.length : 0;
  const text =
    ask.kind === "history"
      ? "One entry for each play: when it was, what was played, and how long you listened. Sonara Migration can read it again, here or on another server."
      : result
        ? `${formatCount(rows)} ${rows === 1 ? "row" : "rows"} with ${result.columns.map((c) => c.label.toLocaleLowerCase()).join(", ")}. ${timeless ? "" : `Days: ${result.period.label}. `}What isn’t known stays empty.`
        : ask.kind === "report"
          ? "Every number of it, as it was counted, with what isn’t known left empty."
          : null;
  if (!text) return null;
  return (
    <p className="text-sm text-pretty text-muted-foreground" data-testid="export-contents">
      {text}
    </p>
  );
}

/** The link that saves the file, or says why it can't be saved any more. */
export function DownloadLink({ file, label = "Save it", ...button }: { file: ExportFile; label?: string } & Omit<ComponentProps<typeof Button>, "children" | "asChild">) {
  const link = useRef<HTMLAnchorElement>(null);
  const checked = useRef(false);
  const check = useMutation({
    mutationFn: () => exportsApi.check(file.id),
    onSuccess: () => {
      checked.current = true;
      link.current?.click();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the file.")),
  });
  return (
    <Button asChild {...button}>
      <a
        ref={link}
        href={exportsApi.href(file.id)}
        download={file.filename ?? ""}
        data-testid="export-download"
        onClick={(e) => {
          if (checked.current) {
            checked.current = false;
            return;
          }
          e.preventDefault();
          if (!check.isPending) check.mutate();
        }}
      >
        <Download aria-hidden /> {label}
        {button.size?.toString().startsWith("icon") ? null : file.size_bytes ? ` (${formatBytes(file.size_bytes)})` : ""}
      </a>
    </Button>
  );
}

/** Follows a file until it's there. */
export function useExport(first: ExportFile) {
  return useQuery({
    queryKey: [...insightsKeys.exports, "file", first.id],
    queryFn: () => exportsApi.get(first.id),
    initialData: first,
    staleTime: 1000,
    retry: retryInsights,
    refetchInterval: (query) => (query.state.data && isWorking(query.state.data) ? 1500 : false),
  });
}

function Made({ first, onClose }: { first: ExportFile; onClose: () => void }) {
  const file = useExport(first).data;
  const working = isWorking(file);
  return (
    <div className="grid gap-4">
      <div role="status" className="flex items-start gap-2 text-sm" data-testid="export-state" data-status={file.status}>
        {working ? <Loader2 className="mt-0.5 size-4 shrink-0 animate-spin motion-reduce:animate-none" aria-hidden /> : file.status === "ready" && <Check className="mt-0.5 size-4 shrink-0" aria-hidden />}
        <div className="grid min-w-0 gap-1">
          {working ? (
            <>
              <p>The file is being made. You can close this: you get a notification when it’s there.</p>
              {file.percent !== null && <Progress value={file.percent} aria-label="How much of the file is made" />}
            </>
          ) : file.status === "ready" ? (
            <>
              <p className="break-words">{file.filename ?? "The file"} is ready.</p>
              {file.expires_at && <p className="text-muted-foreground">It is kept until {formatDateTime(file.expires_at)}.</p>}
              {file.notes.map((n) => (
                <p key={n} className="text-muted-foreground">
                  {n}
                </p>
              ))}
            </>
          ) : (
            <p role="alert" className="text-destructive">
              {file.error?.message ?? (file.status === "cancelled" ? "Making the file was stopped." : "Couldn’t make the file.")}
            </p>
          )}
        </div>
      </div>
      <DialogFooter className="items-center">
        {insightsPageBuilt("exports") && (
          <Button asChild variant="link" className="sm:mr-auto">
            <Link href="/insights/exports">All files</Link>
          </Button>
        )}
        <Button variant="outline" onClick={onClose}>
          Close
        </Button>
        {file.status === "ready" && <DownloadLink file={file} />}
      </DialogFooter>
    </div>
  );
}

/** A button that opens the dialog; nothing for people who may not make files (`insights.use`). */
export function ExportButton({ canCreate, label = "Save as a file", ask, result, chart, name, people, ...button }: Omit<ComponentProps<typeof ExportDialog>, "onClose"> & { canCreate: boolean; label?: string } & Omit<ComponentProps<typeof Button>, "name" | "onClick" | "children">) {
  const [open, setOpen] = useState(false);
  if (!canCreate) return null;
  return (
    <>
      <Button variant="outline" {...button} onClick={() => setOpen(true)} data-testid="insights-export">
        <Download aria-hidden /> {label}
      </Button>
      {open && <ExportDialog ask={ask} result={result} chart={chart} name={name} people={people} onClose={() => setOpen(false)} />}
    </>
  );
}

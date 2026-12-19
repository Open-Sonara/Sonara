"use client";

/** Sonara Insights (Phase 43, 58.38): when a report is made by itself, how it comes, and how many are kept. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { type ReactNode, useId, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { reportsApi } from "@/lib/insights/w4/api";
import { DAY_NAMES, MODE_NAMES, MONTH_NAMES, nextTimes, scheduleOf, scheduleProblems, scheduleText, timeText, WEEKDAYS } from "@/lib/insights/w4/schedule";
import type { Report, ReportBody, ReportFormat, ReportSchedule, ScheduleMode, Weekday } from "@/lib/insights/w4/types";
import { useOpener } from "@/components/ui/use-focus-return";
import { keepReport } from "@/lib/insights/w4/use-reports";
import { timeZones } from "@/lib/rewind/rewind";

const LINK = "rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";

/** Changes one thing of a report. Nothing else of it is sent, so what was saved somewhere else meanwhile stays as it is. */
export function useChangeReport(report: Pick<Report, "id" | "version">, onDone?: (report: Report) => void) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (change: Partial<Omit<ReportBody, "config">>) => {
      try {
        return await reportsApi.update(report.id, { version: report.version, ...change });
      } catch (error) {
        const current = isApiError(error) && error.status === 409 ? error.details?.current_version : undefined;
        if (typeof current !== "number") throw error;
        return reportsApi.update(report.id, { version: current, ...change });
      }
    },
    onSuccess: (next) => {
      keepReport(client, next);
      onDone?.(next);
    },
  });
}

function SettingsDialog({ title, text, error, busy, onSave, onClose, children, testId }: { title: string; text: string; error: unknown; busy: boolean; onSave: () => void; onClose: () => void; children: ReactNode; testId: string }) {
  const back = useOpener();
  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-lg" onCloseAutoFocus={back} data-testid={testId}>
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            e.stopPropagation();
            onSave();
          }}
        >
          <DialogHeader>
            <DialogTitle>{title}</DialogTitle>
            <DialogDescription>{text}</DialogDescription>
          </DialogHeader>
          {children}
          {error ? (
            <p role="alert" className="text-sm text-destructive">
              {errorMessage(error, "Couldn’t save it.")}
            </p>
          ) : null}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>
              Cancel
            </Button>
            <Button type="submit" disabled={busy}>
              {busy ? "Saving…" : "Save"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const options = (names: readonly string[]) => names.map((label, i) => ({ value: String(i + 1), label }));

/** The fields of a schedule, with what they mean and the next three times. */
export function ScheduleFields({ value, zone, problems, onChange }: { value: ReportSchedule; zone: string; problems: Partial<Record<string, string>>; onChange: (value: ReportSchedule) => void }) {
  const id = useId();
  const zones = useMemo(() => timeZones(), []);
  const [now] = useState(() => new Date());
  const s = scheduleOf(value);
  const set = (part: Partial<ReportSchedule>) => onChange({ ...value, ...part });
  const toggle = (day: Weekday, on: boolean) => set({ days: WEEKDAYS.filter((d) => (d === day ? on : s.days?.includes(d))) });
  const next = nextTimes(value, zone, now);
  const at = value.timezone || zone;
  return (
    <div className="grid gap-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="How often" error={problems.mode}>
          {(c) => <SelectField {...c} value={value.mode} onValueChange={(mode) => set({ mode })} options={(Object.keys(MODE_NAMES) as ScheduleMode[]).map((m) => ({ value: m, label: MODE_NAMES[m] }))} />}
        </FormField>
        {s.mode !== "cron" && (
          <FormField label="Time" error={problems.time}>
            {(c) => <Input {...c} type="time" value={s.time ?? ""} onChange={(e) => set({ time: e.target.value })} />}
          </FormField>
        )}
        {s.mode === "quarterly" && (
          <FormField label="In which of its months" error={problems.month_of_quarter}>
            {(c) => <SelectField {...c} value={String(s.month_of_quarter)} onValueChange={(v) => set({ month_of_quarter: Number(v) })} options={options(["The first", "The second", "The third"])} />}
          </FormField>
        )}
        {s.mode === "yearly" && (
          <FormField label="In" error={problems.month}>
            {(c) => <SelectField {...c} value={String(s.month)} onValueChange={(v) => set({ month: Number(v) })} options={options(MONTH_NAMES)} />}
          </FormField>
        )}
        {s.day_of_month !== undefined && (
          <FormField label="On day" error={problems.day_of_month} hint={s.mode === "yearly" ? undefined : "31 is the last day of every month."}>
            {(c) => <NumberInput {...c} value={s.day_of_month ?? null} onValueChange={(day_of_month) => set({ day_of_month })} />}
          </FormField>
        )}
        {s.mode === "cron" && (
          <FormField label="Cron expression" error={problems.cron} hint="Minute, hour, day of the month, month, weekday. Once an hour at most.">
            {(c) => <Input {...c} value={s.cron ?? ""} className="font-mono" dir="ltr" spellCheck={false} onChange={(e) => set({ cron: e.target.value })} />}
          </FormField>
        )}
      </div>
      {s.mode === "weekly" && (
        <fieldset aria-describedby={problems.days ? `${id}-days` : undefined}>
          <legend className="mb-2 text-sm font-medium">Days</legend>
          <div className="flex flex-wrap gap-x-4 gap-y-2">
            {WEEKDAYS.map((day) => (
              <div key={day} className="flex min-h-6 items-center gap-2">
                <Checkbox id={`${id}-${day}`} checked={s.days?.includes(day) ?? false} onCheckedChange={(on) => toggle(day, on === true)} />
                <Label htmlFor={`${id}-${day}`} className="font-normal">
                  {DAY_NAMES[day]}
                </Label>
              </div>
            ))}
          </div>
          {problems.days && (
            <p id={`${id}-days`} role="alert" className="mt-2 text-sm text-destructive">
              {problems.days}
            </p>
          )}
        </fieldset>
      )}
      <FormField label="Time zone" optional error={problems.timezone} hint={`Empty: yours (${zone}), also when you change it.`}>
        {(c) => (
          <>
            <Input {...c} list={`${id}-zones`} value={value.timezone ?? ""} placeholder={zone} dir="ltr" onChange={(e) => set({ timezone: e.target.value.trim() || null })} />
            <datalist id={`${id}-zones`}>
              {zones.map((z) => (
                <option key={z} value={z} />
              ))}
            </datalist>
          </>
        )}
      </FormField>
      <div className="grid gap-1 rounded-lg bg-muted/50 p-3 text-sm" role="status" data-testid="schedule-next">
        {next.length > 0 ? (
          <>
            <p className="font-medium">{scheduleText(value)}. Next:</p>
            <ul className="grid gap-0.5 text-muted-foreground">
              {next.map((t) => (
                <li key={t.getTime()}>{timeText(t, at)}</li>
              ))}
            </ul>
          </>
        ) : (
          <p className="text-muted-foreground">Choose when to see the next three times.</p>
        )}
      </div>
    </div>
  );
}

const START: ReportSchedule = { mode: "weekly", time: "07:00", days: ["mon"] };

export function ScheduleDialog({ report, onClose }: { report: Report; onClose: () => void }) {
  const zone = useInsightsStatus().data?.timezone ?? "UTC";
  const [on, setOn] = useState(report.schedule === null || report.enabled);
  const [schedule, setSchedule] = useState<ReportSchedule>(report.schedule ?? START);
  const [tried, setTried] = useState(false);
  const save = useChangeReport(report, onClose);
  const found = scheduleProblems(schedule);
  const refused = isApiError(save.error) ? Object.fromEntries(Object.entries(save.error.fieldErrors).map(([key, text]) => [key.replace(/^schedule\./, ""), text])) : {};
  const problems = tried && Object.keys(found).length ? found : refused;
  return (
    <SettingsDialog
      title="When it’s made"
      text="Each one is about the time that had just ended, such as last week, unless the report says otherwise."
      error={Object.keys(problems).length ? null : save.error}
      busy={save.isPending}
      onSave={() => {
        setTried(true);
        if (!on) save.mutate(report.schedule ? { enabled: false } : { schedule: null });
        else if (Object.keys(found).length === 0) save.mutate({ schedule: scheduleOf(schedule), enabled: true });
      }}
      onClose={onClose}
      testId="report-schedule-dialog"
    >
      <SwitchRow className="py-0" title="Make it by itself" description={on ? undefined : "It’s only made when you ask for it."} control={(c) => <Switch {...c} checked={on} onCheckedChange={setOn} />} />
      {on && <ScheduleFields value={schedule} zone={zone} problems={problems} onChange={setSchedule} />}
    </SettingsDialog>
  );
}

const FORMATS: { format: ReportFormat; label: string; text: string }[] = [
  { format: "pdf", label: "PDF", text: "To read and print." },
  { format: "csv", label: "CSV", text: "For a spreadsheet." },
  { format: "json", label: "JSON", text: "For programs." },
  { format: "jsonl", label: "JSON Lines", text: "For programs, one line for each row." },
];
export const formatName = (format: ReportFormat) => FORMATS.find((f) => f.format === format)?.label ?? format;

export function DeliveryDialog({ report, onClose }: { report: Report; onClose: () => void }) {
  const id = useId();
  const [notify, setNotify] = useState(report.delivery.notify);
  const [formats, setFormats] = useState<ReportFormat[]>(report.formats);
  const [keep, setKeep] = useState(report.keep_runs);
  const [tried, setTried] = useState(false);
  const save = useChangeReport(report, onClose);
  const valid = Number.isInteger(keep) && keep >= 1 && keep <= 500;
  return (
    <SettingsDialog
      title="How you get it"
      text="For the ones that are made by themselves."
      error={save.error}
      busy={save.isPending}
      onSave={() => {
        setTried(true);
        if (valid) save.mutate({ notify, formats, keep_runs: keep });
      }}
      onClose={onClose}
      testId="report-delivery-dialog"
    >
      <SwitchRow className="py-0" title="Notification" description="A message in Sonara when it’s there, with a link to it." control={(c) => <Switch {...c} checked={notify} onCheckedChange={setNotify} />} />
      <p className="text-sm text-pretty text-muted-foreground" data-testid="report-mail-hint">
        Sonara doesn’t send mail. The notification can also go to Discord (
        <Link href="/settings/notifications" className={LINK}>
          notification settings
        </Link>
        ), or a module can pass it on.
      </p>
      <fieldset className="grid gap-2">
        <legend className="mb-2 text-sm font-medium">Also make files of it</legend>
        {FORMATS.map((f) => (
          <div key={f.format} className="flex items-start gap-2">
            <Checkbox id={`${id}-${f.format}`} className="mt-0.5" checked={formats.includes(f.format)} onCheckedChange={(on) => setFormats(FORMATS.map((x) => x.format).filter((x) => (x === f.format ? on === true : formats.includes(x))))} />
            <Label htmlFor={`${id}-${f.format}`} className="block font-normal">
              {f.label} <span className="text-muted-foreground">{f.text}</span>
            </Label>
          </div>
        ))}
      </fieldset>
      <FormField label="Keep the latest" hint="Older ones are deleted, except for those you always keep." error={tried && !valid ? "Enter a number from 1 to 500." : null}>
        {(c) => <NumberInput {...c} className="max-w-32" value={Number.isNaN(keep) ? null : keep} onValueChange={setKeep} />}
      </FormField>
    </SettingsDialog>
  );
}

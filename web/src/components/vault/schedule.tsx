"use client";

/**
 * Sonara Vault (Phase 40), W1: scheduled backups (`/vault/schedule`, vault.manage): each policy's next runs in its own
 * time zone, its fixed start delay, whether missed runs are caught up, the last run and success, and runs that were
 * skipped or are overdue, with why.
 */
import { useQuery } from "@tanstack/react-query";
import { CalendarClock } from "lucide-react";
import Link from "next/link";
import { EmptyState } from "@/components/ui/states";
import { opsKeys, vaultApi } from "@/lib/vault/api";
import { formatCount, formatInZone, formatMinutes, formatSeconds } from "@/lib/vault/format";
import { label, SKIP_REASON_LABELS } from "@/lib/vault/labels";
import type { ScheduleItem } from "@/lib/vault/types";
import { formatDateTime } from "@/lib/utils/format";
import { Badge, QueryState, Section, VaultPage } from "./shared";

/** The schedule's state in words and a tone. */
export function scheduleState(item: Pick<ScheduleItem, "enabled" | "needs_review" | "mode" | "overdue">): { text: string; tone: "good" | "warning" | "bad" | "neutral" } {
  if (item.needs_review) return { text: "Needs review", tone: "warning" };
  if (!item.enabled) return { text: "Turned off", tone: "neutral" };
  if (item.overdue) return { text: "Overdue", tone: "bad" };
  if (item.mode === "manual") return { text: "Run by hand", tone: "neutral" };
  return { text: "Scheduled", tone: "good" };
}

function ScheduleRow({ item }: { item: ScheduleItem }) {
  const state = scheduleState(item);
  return (
    <li className="grid gap-2 rounded-lg border p-3 text-sm" data-testid="vault-schedule-row">
      <div className="flex flex-wrap items-center gap-2">
        <Link href={`/vault/policies/${item.policy_id}`} className="font-medium underline-offset-4 hover:underline">
          {item.policy_name}
        </Link>
        <Badge tone={state.tone}>{state.text}</Badge>
      </div>
      <p className="text-muted-foreground">
        {item.description}
        {item.mode !== "manual" ? ` · time zone ${item.timezone}` : ""}
      </p>
      {item.next_runs.length > 0 ? (
        <div>
          <p className="text-muted-foreground">Next runs:</p>
          <ol className="grid gap-0.5">
            {item.next_runs.map((at) => (
              <li key={at} className="tabular-nums">
                {formatInZone(at, item.timezone)}
              </li>
            ))}
          </ol>
        </div>
      ) : (
        item.enabled && !item.needs_review && item.mode !== "manual" && <p className="text-muted-foreground">No upcoming run.</p>
      )}
      {item.jitter_applied_s > 0 && <p className="text-muted-foreground">Starts {formatSeconds(item.jitter_applied_s)} after each scheduled time (a fixed delay so policies don’t start together).</p>}
      {item.mode !== "manual" && <p className="text-muted-foreground">{item.catch_up ? "Missed runs are caught up once when the server is back." : "Missed runs are skipped."}</p>}
      <p className="text-muted-foreground">
        Last run: {item.last_run_at ? formatDateTime(item.last_run_at) : "never"} · last success: {item.last_success_at ? formatDateTime(item.last_success_at) : "never"}
        {item.last_failure_at && (!item.last_success_at || Date.parse(item.last_failure_at) > Date.parse(item.last_success_at)) ? ` · last failure: ${formatDateTime(item.last_failure_at)}` : ""}
      </p>
      {item.overdue && (
        <p className="font-medium">
          No successful backup {item.expected_every_minutes ? `within the expected ${formatMinutes(item.expected_every_minutes)}` : "when one was expected"}. <Link href="/vault/jobs" className="underline underline-offset-4">Check the jobs</Link>.
        </p>
      )}
      {(item.skipped > 0 || item.missed > 0) && (
        <p className="text-muted-foreground">
          {item.skipped > 0 ? `${formatCount(item.skipped)} skipped` : ""}
          {item.skipped > 0 && item.missed > 0 ? ", " : ""}
          {item.missed > 0 ? `${formatCount(item.missed)} missed` : ""}
          {item.last_skip_reason ? `; the last one${item.last_skipped_at ? ` (${formatDateTime(item.last_skipped_at)})` : ""} because ${label(SKIP_REASON_LABELS, item.last_skip_reason)}` : ""}.
        </p>
      )}
    </li>
  );
}

function ScheduleBody() {
  const query = useQuery({ queryKey: opsKeys.schedule, queryFn: () => vaultApi.schedule(3) });
  return (
    <Section id="schedule" title="Scheduled backups" description="When each policy runs next, in its time zone, and what happened to earlier runs.">
      <QueryState query={query} label="Loading the schedule" errorTitle="Couldn’t load the schedule">
        {(data) =>
          data.items.length === 0 ? (
            <EmptyState
              icon={CalendarClock}
              title="No policies yet"
              description={
                <>
                  Backups run on the schedules of their policies. <Link href="/vault/policies" className="underline underline-offset-4">Create a policy</Link>.
                </>
              }
            />
          ) : (
            <ul className="grid gap-2">
              {data.items.map((item) => (
                <ScheduleRow key={item.policy_id} item={item} />
              ))}
            </ul>
          )
        }
      </QueryState>
    </Section>
  );
}

export function SchedulePage() {
  return (
    <VaultPage permission="vault.manage">
      <ScheduleBody />
    </VaultPage>
  );
}

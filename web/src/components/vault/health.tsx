"use client";

/**
 * Sonara Vault (Phase 40), W1: protection health (`/vault/health`, vault.manage): open alerts with where to act, each
 * policy's recovery objectives (met, at risk, missed or not known, with the server's reasons), verification and
 * restore-test state, destinations' health and damaged objects, unprotected data, keys without a recovery copy, and
 * whether PostgreSQL archives WAL on its own (point-in-time recovery is reported, never set up, by Sonara).
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { opsKeys, vaultApi } from "@/lib/vault/api";
import { formatCount, formatMinutes, formatSeconds } from "@/lib/vault/format";
import { coverageTone, COVERAGE_STATE_LABELS, HEALTH_LABELS, healthTone, label, OBJECTIVE_STATUS_LABELS, objectiveTone, ROLE_LABELS } from "@/lib/vault/labels";
import type { Health, Objectives, Overview } from "@/lib/vault/types";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { AlertList } from "./overview";
import { Badge, Panel, QueryState, Section, VaultPage } from "./shared";

/** The recovery point objective in words: how old the newest point is against the objective. */
export function rpoText(o: Objectives): string {
  if (!o.rpo_minutes) return o.point_age_minutes != null ? `No objective set. The newest point is ${formatMinutes(o.point_age_minutes)} old.` : "No objective set.";
  if (o.point_age_minutes == null) return `Objective ${formatMinutes(o.rpo_minutes)}: there is no usable recovery point.`;
  return `Objective ${formatMinutes(o.rpo_minutes)}; the newest point is ${formatMinutes(o.point_age_minutes)} old.`;
}

/** The recovery time objective in words, saying whether the restore time was measured or estimated. */
export function rtoText(o: Objectives): string {
  const measured = o.restore_minutes?.measured;
  const estimated = o.restore_minutes?.estimated;
  const took = measured
    ? `the last ${measured.source === "restore_test" ? "restore test" : "restore"} took ${formatSeconds(measured.seconds)}`
    : estimated
      ? `a restore would take about ${formatSeconds(estimated.seconds)} (estimate)`
      : "restore time not measured yet";
  if (!o.rto_minutes) return `No objective set; ${took}.`;
  return `Objective ${formatMinutes(o.rto_minutes)}; ${took}.`;
}

function ObjectivesList({ health }: { health: Health }) {
  const enabled = health.policies.filter((p) => p.enabled);
  if (enabled.length === 0) return <p className="text-sm text-muted-foreground">No turned-on policies.</p>;
  return (
    <ul className="grid gap-3" data-testid="vault-objectives">
      {enabled.map(({ id, name, objectives: o }) => (
        <li key={id} className="grid gap-2 rounded-lg border p-3 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <Link href={`/vault/policies/${id}`} className="font-medium underline-offset-4 hover:underline">
              {name}
            </Link>
            <Badge tone={objectiveTone(o.status)}>{label(OBJECTIVE_STATUS_LABELS, o.status)}</Badge>
          </div>
          <dl className="grid gap-1 text-muted-foreground sm:grid-cols-2">
            <div>
              <dt className="inline font-medium text-foreground">Recovery point: </dt>
              <dd className="inline">{rpoText(o)}</dd>
            </div>
            <div>
              <dt className="inline font-medium text-foreground">Recovery time: </dt>
              <dd className="inline">{rtoText(o)}</dd>
            </div>
            <div>
              <dt className="inline font-medium text-foreground">Verified: </dt>
              <dd className="inline">{o.verified ? (o.latest_verified_at ? formatDateTime(o.latest_verified_at) : "yes") : "not yet"}</dd>
            </div>
            <div>
              <dt className="inline font-medium text-foreground">Restore tested: </dt>
              <dd className="inline">
                {o.restore_tested ? (o.last_restore_test_at ? formatDateTime(o.last_restore_test_at) : "yes") : "not yet"}
                {o.restore_test_overdue ? " (overdue)" : ""}
              </dd>
            </div>
            <div>
              <dt className="inline font-medium text-foreground">Copy off this server: </dt>
              <dd className="inline">{o.independent_copy ? "yes" : "no"}</dd>
            </div>
          </dl>
          {o.reasons.length > 0 && (
            <ul className="list-disc pl-5">
              {o.reasons.map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
          )}
        </li>
      ))}
    </ul>
  );
}

function Destinations({ health }: { health: Health }) {
  if (health.destinations.length === 0) return <p className="text-sm text-muted-foreground">No destinations.</p>;
  return (
    <ul className="grid gap-2">
      {health.destinations.map((d) => (
        <li key={d.id} className="grid gap-1 rounded-lg border p-3 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{d.name}</span>
            <Badge tone={healthTone(d.health)}>{label(HEALTH_LABELS, d.health)}</Badge>
            {!d.enabled && <Badge tone="neutral">Turned off</Badge>}
            <span className="text-xs text-muted-foreground">{label(ROLE_LABELS, d.role)}</span>
          </div>
          <p className="text-muted-foreground">
            {formatBytes(d.stored_bytes)} in {formatCount(d.object_count)} objects · last checked {d.last_check_at ? formatDateTime(d.last_check_at) : "never"}
          </p>
          {(d.damaged_objects > 0 || d.missing_objects > 0) && (
            <p className="text-destructive">
              {formatCount(d.damaged_objects)} damaged and {formatCount(d.missing_objects)} missing objects found by verification.
            </p>
          )}
          {d.last_error && <p className="text-destructive">Last error: {d.last_error}</p>}
        </li>
      ))}
    </ul>
  );
}

function Unprotected({ health }: { health: Health }) {
  const assets = health.unprotected_assets;
  const rows: [string, { total: number; unprotected: number; no_copy: number }][] = [
    ["Audio files", assets.audio],
    ["Music videos", assets.video],
    ["Artwork", assets.artwork],
  ];
  return (
    <div className="grid gap-3">
      <ul className="grid gap-2 sm:grid-cols-2">
        {health.categories.map((c) => (
          <li key={c.category} className="flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-sm">
            <span>{c.label}</span>
            <Badge tone={coverageTone(c.status)}>{label(COVERAGE_STATE_LABELS, c.status)}</Badge>
          </li>
        ))}
      </ul>
      <dl className="grid gap-2 text-sm sm:grid-cols-3">
        {rows.map(([name, row]) => (
          <div key={name} className="rounded-lg border px-3 py-2">
            <dt className="text-muted-foreground">{name}</dt>
            <dd>
              <span className="font-medium">{formatCount(row.unprotected)}</span> of {formatCount(row.total)} without a copy off this server
              {row.no_copy > 0 ? `; ${formatCount(row.no_copy)} with no copy at all` : ""}
            </dd>
          </div>
        ))}
      </dl>
      {assets.independent_destinations === 0 && <p className="text-sm text-muted-foreground">No destination is independent of this server, so nothing survives losing it.</p>}
    </div>
  );
}

function Keys({ overview }: { overview: Overview }) {
  const missing = overview.encryption.keys.filter((k) => !k.independent_path);
  if (overview.encryption.keys.length === 0) return <p className="text-sm text-muted-foreground">No encryption keys.</p>;
  if (missing.length === 0) return <p className="text-sm text-muted-foreground">Every active key has a recovery copy (a kit, a passphrase or an offline key).</p>;
  return (
    <div className="grid gap-2 text-sm">
      <p>Without a recovery copy, these keys’ backups can’t be read if this server is lost:</p>
      <ul className="list-disc pl-5">
        {missing.map((k) => (
          <li key={k.key_id}>{k.label}</li>
        ))}
      </ul>
      <Link href="/vault/settings#keys" className="w-fit font-medium text-primary underline-offset-4 hover:underline">
        Export a recovery kit
      </Link>
    </div>
  );
}

function Pitr({ health }: { health: Health }) {
  const { pitr } = health;
  return (
    <div className="grid gap-1 text-sm" data-testid="vault-pitr">
      <p className="font-medium">{pitr.message}</p>
      <p className="text-muted-foreground">Sonara doesn’t set up or check point-in-time recovery; this is what PostgreSQL reports about its own archiving.</p>
      {pitr.archiver && (
        <p className="text-muted-foreground">
          {formatCount(pitr.archiver.archived_count)} WAL files archived{pitr.archiver.last_archived_at ? `, the last ${formatDateTime(pitr.archiver.last_archived_at)}` : ""}; {formatCount(pitr.archiver.failed_count)} failed
          {pitr.archiver.last_failed_at ? `, the last ${formatDateTime(pitr.archiver.last_failed_at)}` : ""}.
        </p>
      )}
    </div>
  );
}

function HealthBody() {
  const health = useQuery({ queryKey: opsKeys.health, queryFn: vaultApi.health });
  const overview = useQuery({ queryKey: opsKeys.overview, queryFn: vaultApi.overview });
  return (
    <QueryState query={health} label="Loading protection health" errorTitle="Couldn’t load protection health" rows={5}>
      {(data) => (
        <div className="grid gap-8" data-testid="vault-health">
          <p className="text-sm text-muted-foreground">Checked {formatDateTime(data.checked_at)}.</p>
          <Section id="alerts" title="Open alerts">
            <AlertList alerts={data.alerts} />
          </Section>
          <Section id="objectives" title="Recovery objectives, verification and restore tests">
            <ObjectivesList health={data} />
          </Section>
          <Section id="destinations" title="Destinations">
            <Destinations health={data} />
          </Section>
          <Section id="unprotected" title="Unprotected data">
            <Unprotected health={data} />
          </Section>
          <Section id="keys" title="Encryption keys">
            {overview.data ? <Keys overview={overview.data} /> : overview.isError ? <p className="text-sm text-muted-foreground">Couldn’t load the keys.</p> : null}
          </Section>
          <Section id="pitr" title="Point-in-time recovery">
            <Panel>
              <Pitr health={data} />
            </Panel>
          </Section>
        </div>
      )}
    </QueryState>
  );
}

export function HealthPage() {
  return (
    <VaultPage permission="vault.manage">
      <HealthBody />
    </VaultPage>
  );
}

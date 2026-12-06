"use client";

/**
 * Sonara Migration (Phase 38), MX: Connected sources (`/migration/sources`) and a source's page
 * (`/migration/sources/[id]`): its state, the capability report from the adapter's live check (the seven levels with
 * reasons), testing the connection, disconnecting (the credential is deleted; the source stays with its history), and
 * the credential's hint only: a credential is never shown again after it's saved.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ChevronRight, KeyRound, Plug, PlugZap, Plus, RefreshCw, Unplug } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Switch } from "@/components/ui/switch";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { wizardHref } from "@/lib/migration/center";
import type { CredentialHint, SourceState, SourceView } from "@/lib/migration/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { CapabilityReportView } from "./capability-report";
import { availableParts, SOURCE_PARTS } from "./parts";
import { PartPanel, Section, useCanManage } from "./shared";
import { usePlansList, useSourcesList } from "./use-names";

const STATE_LABELS: Record<SourceState, string> = { active: "Connected", error: "Connection problem", disconnected: "Disconnected" };
const STATE_TONES: Record<SourceState, "good" | "bad" | "neutral"> = { active: "good", error: "bad", disconnected: "neutral" };
const CREDENTIAL_LABELS: Record<CredentialHint["kind"], string> = { api_key: "API key", token: "Access token", password: "Password", oauth_ref: "Connected account" };

function SourceStateBadge({ state }: { state: SourceState }) {
  return <ToneBadge tone={STATE_TONES[state]}>{STATE_LABELS[state]}</ToneBadge>;
}

/** What the API says about a credential: its kind and the last characters of a long secret, never the value. */
export function CredentialSummary({ credential }: { credential: CredentialHint | null }) {
  if (!credential) return <p className="text-sm text-muted-foreground">No credential is stored for this source.</p>;
  const removal = credential.remove_after === "completion" ? "Deleted when the migration that uses it finishes." : credential.remove_after === "timestamp" && credential.expires_at ? `Deleted ${formatRelativeTime(credential.expires_at)}.` : "Kept for later synchronizations until you disconnect the source.";
  return (
    <dl className="grid gap-1 text-sm" data-testid="credential-hint">
      <div className="flex flex-wrap gap-2">
        <dt className="text-muted-foreground">Credential</dt>
        <dd className="flex items-center gap-1.5">
          <KeyRound className="size-3.5 text-muted-foreground" aria-hidden />
          {CREDENTIAL_LABELS[credential.kind]}
          {credential.key_hint ? <span className="font-mono">ending in {credential.key_hint}</span> : null}
        </dd>
      </div>
      <div className="flex flex-wrap gap-2">
        <dt className="text-muted-foreground">Kept</dt>
        <dd>{removal}</dd>
      </div>
      {credential.last_used_at && (
        <div className="flex flex-wrap gap-2">
          <dt className="text-muted-foreground">Last used</dt>
          <dd>{formatRelativeTime(credential.last_used_at)}</dd>
        </div>
      )}
      <p className="text-xs text-muted-foreground">Stored encrypted. Sonara never shows it again; to change it, connect the source again.</p>
    </dl>
  );
}

export function SourcesList() {
  const canManage = useCanManage();
  const [everyone, setEveryone] = useState(false);
  const [disconnected, setDisconnected] = useState(false);
  const sources = useSourcesList(everyone, disconnected);
  return (
    <div className="grid gap-4" data-testid="migration-sources">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div className="grid gap-1">
          <h2 className="text-lg font-semibold tracking-tight">Connected sources</h2>
          <p className="text-sm text-muted-foreground">The apps, servers and export files you migrate from. Connecting a source never changes it and imports nothing by itself.</p>
        </div>
        <Button asChild variant="outline">
          <Link href="/migration/new">
            <Plus aria-hidden /> Connect a source
          </Link>
        </Button>
      </div>
      <div className="flex flex-wrap gap-4">
        <label className="flex items-center gap-2 text-sm">
          <Switch checked={disconnected} onCheckedChange={setDisconnected} aria-label="Show disconnected sources" />
          Show disconnected sources
        </label>
        {canManage && (
          <label className="flex items-center gap-2 text-sm">
            <Switch checked={everyone} onCheckedChange={setEveryone} aria-label="Show everyone’s sources" />
            Everyone’s sources
          </label>
        )}
      </div>
      {sources.isPending ? (
        <LoadingRegion label="Loading sources">
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : sources.isError ? (
        <ErrorState error={sources.error} onRetry={() => void sources.refetch()} />
      ) : sources.data.items.length === 0 ? (
        <EmptyState icon={PlugZap} title="No sources connected" description="Start a migration to connect an app, a server or an export file." />
      ) : (
        <ul className="grid gap-2">
          {sources.data.items.map((s) => (
            <li key={s.id}>
              <Link href={`/migration/sources/${s.id}`} className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border bg-card p-3 outline-none transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring" data-testid="source-row">
                <Plug className="size-4 text-muted-foreground" aria-hidden />
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium">{s.name}</span>
                  <span className="block text-sm text-muted-foreground">
                    {s.scope === "server" ? "Server" : "Personal"}
                    {s.detected_version ? ` · version ${s.detected_version}` : ""}
                    {s.last_tested_at ? ` · checked ${formatRelativeTime(s.last_tested_at)}` : ""}
                  </span>
                </span>
                <SourceStateBadge state={s.state} />
                <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Detail({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid gap-0.5 sm:grid-cols-[10rem_minmax(0,1fr)] sm:gap-3">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}

export function SourceDetail({ id }: { id: string }) {
  const user = useCurrentUser();
  const canManage = useCanManage();
  const queryClient = useQueryClient();
  const [disconnecting, setDisconnecting] = useState(false);
  const source = useQuery({ queryKey: migrationKeys.source(id), queryFn: () => migrationApi.source(id) });
  const report = useQuery({ queryKey: migrationKeys.capabilities(id), queryFn: () => migrationApi.capabilities(id), enabled: source.data?.state !== undefined && source.data.state !== "disconnected", retry: false });
  const plans = usePlansList(canManage);
  const update = (next: SourceView) => {
    queryClient.setQueryData(migrationKeys.source(id), next);
    void queryClient.invalidateQueries({ queryKey: migrationKeys.sources });
  };
  const test = useMutation({
    mutationFn: () => migrationApi.testSource(id),
    onSuccess: (result) => {
      if (result.ok) toast.success(result.detail ?? "The connection works.");
      else toast.error(result.detail ?? "The connection test failed.");
      void queryClient.invalidateQueries({ queryKey: migrationKeys.source(id) });
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const refresh = useMutation({
    mutationFn: () => migrationApi.capabilities(id, true),
    onSuccess: (next) => {
      queryClient.setQueryData(migrationKeys.capabilities(id), next);
      toast.success("Checked what the source offers.");
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const disconnect = useMutation({
    mutationFn: () => migrationApi.disconnectSource(id),
    onSuccess: (next) => {
      update(next);
      toast.success("Disconnected. The credential was deleted; the history stays.");
    },
    onError: (error) => toast.error(errorMessage(error)),
  });

  if (source.isPending) {
    return (
      <LoadingRegion label="Loading the source">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  }
  if (source.isError) {
    if (isApiError(source.error) && source.error.status === 404) return <EmptyState title="Source not found" description="It doesn’t exist, or it isn’t yours." />;
    return <ErrorState error={source.error} onRetry={() => void source.refetch()} />;
  }
  const s = source.data;
  const parts = availableParts(SOURCE_PARTS, user);
  const usedBy = (plans.data?.items ?? []).filter((p) => p.source_id === s.id);
  return (
    <div className="grid gap-6" data-testid="migration-source">
      <div className="grid gap-2">
        <Link href="/migration/sources" className="inline-flex w-fit items-center gap-1 text-sm text-muted-foreground underline-offset-4 hover:underline">
          <ArrowLeft className="size-4" aria-hidden /> Connected sources
        </Link>
        <div className="flex flex-wrap items-center gap-3">
          <h2 className="min-w-0 flex-1 text-xl font-semibold tracking-tight">{s.name}</h2>
          <SourceStateBadge state={s.state} />
        </div>
        {s.last_error && (
          <p role="alert" className="rounded-xl border border-destructive/30 bg-destructive/5 p-3 text-sm">
            {s.last_error}
          </p>
        )}
        {s.state !== "disconnected" && (
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => test.mutate()} disabled={test.isPending}>
              <PlugZap aria-hidden /> Test the connection
            </Button>
            <Button asChild variant="outline">
              <Link href="/migration/new">
                <Plus aria-hidden /> New migration
              </Link>
            </Button>
            <Button variant="destructive" onClick={() => setDisconnecting(true)}>
              <Unplug aria-hidden /> Disconnect
            </Button>
          </div>
        )}
      </div>

      <Section id="source-details" title="Details">
        <dl className="grid gap-2 text-sm">
          <Detail label="Type">{s.adapter}</Detail>
          <Detail label="Scope">{s.scope === "server" ? "A whole server (administrators)" : "Your own account"}</Detail>
          {s.base_url && <Detail label="Address">{s.base_url}</Detail>}
          {s.account_ref && <Detail label="Account">{s.account_ref}</Detail>}
          {s.detected_version && <Detail label="Version">{s.detected_version}</Detail>}
          {s.upload_ids.length > 0 && <Detail label="Files">{s.upload_ids.length === 1 ? "1 uploaded file" : `${s.upload_ids.length} uploaded files`}</Detail>}
          <Detail label="Connected">{formatDateTime(s.created_at)}</Detail>
          {s.last_tested_at && <Detail label="Last checked">{formatDateTime(s.last_tested_at)}</Detail>}
          {s.disconnected_at && <Detail label="Disconnected">{formatDateTime(s.disconnected_at)}</Detail>}
        </dl>
        <CredentialSummary credential={s.credential} />
      </Section>

      {s.state !== "disconnected" && (
        <Section
          id="source-capabilities"
          title="What the source offers"
          action={
            <Button variant="outline" size="sm" onClick={() => refresh.mutate()} disabled={refresh.isPending}>
              <RefreshCw aria-hidden /> Check again
            </Button>
          }
        >
          {report.isPending ? (
            <LoadingRegion label="Checking the source">
              <ListSkeleton rows={3} />
            </LoadingRegion>
          ) : report.isError ? (
            <ErrorState error={report.error} title="Couldn’t check the source" onRetry={() => void report.refetch()} />
          ) : (
            <CapabilityReportView report={report.data} />
          )}
        </Section>
      )}

      {usedBy.length > 0 && (
        <Section id="source-plans" title="Saved configurations using it">
          <ul className="grid gap-1 text-sm">
            {usedBy.map((p) => (
              <li key={p.id}>
                <Link href={p.state === "draft" ? wizardHref(p.id) : `/migration/plans/${p.id}`} className="underline-offset-4 hover:underline">
                  {p.name}
                </Link>
              </li>
            ))}
          </ul>
        </Section>
      )}

      {s.state !== "disconnected" &&
        parts.map((part) => (
          <PartPanel key={part.heading} heading={part.heading}>
            <part.Component source={s} canManage={canManage} />
          </PartPanel>
        ))}

      <ConfirmDialog
        open={disconnecting}
        onOpenChange={setDisconnecting}
        title={`Disconnect ${s.name}?`}
        description="Sonara deletes the stored credential and stops using this source. Nothing is deleted from the source or from Sonara: what was imported, the mappings and the history stay. Refused while a migration from it is running."
        confirmLabel="Disconnect"
        destructive
        onConfirm={() => disconnect.mutateAsync()}
      />
    </div>
  );
}

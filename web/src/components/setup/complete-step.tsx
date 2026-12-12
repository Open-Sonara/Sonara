"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { ArrowRightLeft, FolderOpen } from "lucide-react";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { IntegrationList } from "@/components/settings/integration-list";
import { RootHealthSummary, rootHealthProblem } from "@/components/settings/root-health";
import { ServiceList } from "@/components/settings/system-status";
import { setupApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { SetupSummary } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { visibleMigrationSections } from "@/lib/migration/nav";
import { describeInterval } from "@/lib/utils/settings-validation";
import { renderTemplatePreview } from "@/lib/utils/template";
import { opsKeys, vaultApi } from "@/lib/vault/api";
import type { VaultPolicy } from "@/lib/vault/types";
import { StepFooter, StepHeader } from "./step-layout";

const QUALITY_LABEL: Record<string, string> = {
  original: "Original",
  high: "High",
  standard: "Standard",
  data_saver: "Data saver",
  custom: "Custom",
};

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="grid gap-3" aria-label={title}>
      <h2 className="text-sm font-semibold uppercase tracking-[0.08em] text-muted-foreground">{title}</h2>
      {children}
    </section>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid gap-0.5 py-2 sm:grid-cols-[12rem_1fr] sm:gap-4">
      <dt className="text-sm text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words text-sm">{children}</dd>
    </div>
  );
}

/** The Essential Protection policy Vault made from the backup settings (Phase 40): the oldest one, or null. */
export function essentialPolicy<T extends Pick<VaultPolicy, "profile_key" | "created_at">>(items: T[]): T | null {
  return items.filter((p) => p.profile_key === "essential_protection").sort((a, b) => a.created_at.localeCompare(b.created_at))[0] ?? null;
}

/** What backs this server up: the Essential Protection policy and its schedule (there is no maintenance hour, VX1). */
function BackupsRow() {
  const { user } = useAuth();
  const allowed = hasPermission(user, "vault.manage");
  const policies = useQuery({ queryKey: opsKeys.policies, queryFn: vaultApi.policies, enabled: allowed });
  let text: string;
  if (!allowed) text = "Managed in Vault by people who manage backups";
  else if (policies.isPending) text = "Loading…";
  else if (policies.isError) text = "Couldn’t load the backup policies. Check them in Vault after setup.";
  else {
    const policy = essentialPolicy(policies.data.items);
    const where = policy?.destinations.map((d) => d.name ?? "a destination that no longer exists").join(", ");
    if (policy) text = `${policy.name}: ${policy.enabled ? policy.schedule_description : "turned off"}${where ? `, stored on ${where}` : ""}`;
    else text = policies.data.items.length ? `${policies.data.items.length.toLocaleString("en-US")} backup policies in Vault` : "No backup policy yet. Add one in Vault.";
  }
  return (
    <Row label="Backups">
      <span data-testid="setup-backups">{text}</span>
    </Row>
  );
}

function SettingsSummary({ summary }: { summary: SetupSummary }) {
  const { audio, library, background, accounts } = summary.settings;
  return (
    <dl className="divide-y rounded-xl border bg-card px-4">
      <Row label="Preferred formats">{audio.preferred_formats.map((f) => f.toUpperCase()).join(" → ")}</Row>
      <Row label="Default quality">{QUALITY_LABEL[audio.default_streaming_quality] ?? audio.default_streaming_quality}</Row>
      <Row label="Transcoding">
        {audio.transcoding.enabled
          ? `${audio.transcoding.codec.toUpperCase()} at ${audio.transcoding.high_kbps} / ${audio.transcoding.standard_kbps} / ${audio.transcoding.data_saver_kbps} kbps`
          : "Off"}
      </Row>
      <Row label="Storage limit">{audio.storage_limit_gb === null ? "Unlimited" : `${audio.storage_limit_gb} GB`}</Row>
      <Row label="Organization">
        <code className="font-mono text-xs">{renderTemplatePreview(library.organization_template)}</code>
      </Row>
      <Row label="Enrichment">{library.enrichment.enabled ? library.enrichment.providers.join(", ") || "On" : "Off"}</Row>
      <Row label="Scheduled scans">{background.scan_enabled ? describeInterval(background.scan_interval_minutes) : "Off"}</Row>
      <BackupsRow />
      <Row label="Registration">{accounts.public_registration ? "Open to anyone" : "Invite only"}</Row>
    </dl>
  );
}

export function CompleteStep({ onBack }: { onBack: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const summary = useQuery({ queryKey: queryKeys.setupSummary, queryFn: setupApi.summary });
  // Phase 38: an optional way into the Migration center once its pages work here; never a required step (MX41).
  const migration = visibleMigrationSections(user).length > 0;

  // the variable is where to go afterwards ("/" or the Migration center)
  const finish = useMutation<SetupSummary, Error, string>({
    mutationFn: () => setupApi.complete(),
    onSuccess: async (_summary, next) => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.setupStatus });
      await queryClient.invalidateQueries({ queryKey: queryKeys.systemInfo });
      toast.success("Setup complete. Welcome to Sonara.");
      router.replace(next);
    },
    onError: async (error) => {
      if (isApiError(error) && error.code === "setup_already_completed") {
        await queryClient.invalidateQueries({ queryKey: queryKeys.setupStatus });
        router.replace("/");
        return;
      }
      toast.error(errorMessage(error, "Couldn’t complete setup."));
    },
  });

  return (
    <div className="grid gap-6">
      <StepHeader title="Review and finish" description="Here’s how Sonara is configured. Everything can be changed later in Settings." />
      {summary.isPending ? (
        <div className="grid gap-3" aria-hidden>
          <Skeleton className="h-24" />
          <Skeleton className="h-64" />
          <Skeleton className="h-32" />
        </div>
      ) : summary.isError ? (
        <ErrorState error={summary.error} title="Couldn’t load the setup summary" onRetry={() => void summary.refetch()} />
      ) : (
        <>
          <Section title="Library folders">
            {summary.data.library_roots.length === 0 ? (
              <p className="rounded-xl border border-dashed p-4 text-sm text-muted-foreground">
                No library folders. Sonara will start empty; add folders later under Settings → Library folders.
              </p>
            ) : (
              <ul className="grid gap-2">
                {summary.data.library_roots.map((root) => {
                  const problem = rootHealthProblem(root.health);
                  return (
                    <li key={root.id} className="grid gap-1.5 rounded-xl border bg-card p-3">
                      <div className="flex flex-wrap items-center gap-2">
                        <FolderOpen className="size-4 text-muted-foreground" aria-hidden />
                        <span className="text-sm font-medium">{root.name}</span>
                        <span className="break-all font-mono text-xs text-muted-foreground">{root.path}</span>
                        <span className="text-xs text-muted-foreground">
                          {root.read_only ? "· read-only" : ""}
                          {root.managed ? "· managed" : ""}
                        </span>
                      </div>
                      <RootHealthSummary health={root.health} readOnly={root.read_only} />
                      {problem && <p className="text-xs text-destructive">{problem}</p>}
                    </li>
                  );
                })}
              </ul>
            )}
          </Section>
          <Section title="Settings">
            <SettingsSummary summary={summary.data} />
          </Section>
          <Section title="Integrations">
            {summary.data.integrations.length === 0 ? (
              <p className="text-sm text-muted-foreground">No integrations in this build.</p>
            ) : (
              <IntegrationList integrations={summary.data.integrations} compact />
            )}
          </Section>
          {migration && (
            <Section title="Coming from another music app?">
              <div className="flex flex-col gap-3 rounded-xl border bg-card p-4 sm:flex-row sm:items-center sm:justify-between" data-testid="setup-migration">
                <p className="text-sm text-muted-foreground">
                  The Migration center brings playlists, likes, ratings and listening history from other apps and servers, with a preview before anything
                  is imported. You can also open it later from your account menu.
                </p>
                <Button type="button" variant="outline" onClick={() => finish.mutate("/migration")} disabled={finish.isPending || summary.isPending}>
                  <ArrowRightLeft aria-hidden /> Finish and open it
                </Button>
              </div>
            </Section>
          )}
          <Section title="Services">
            <ServiceList services={summary.data.services} />
            {Object.values(summary.data.services).some((s) => s.status !== "ok") && (
              <p className="text-sm text-muted-foreground">
                Some services aren’t healthy. You can still finish setup; background jobs will run once the worker and
                scheduler are up. Check System status in Settings afterwards.
              </p>
            )}
          </Section>
        </>
      )}
      <StepFooter
        onBack={onBack}
        primaryType="button"
        onPrimary={() => finish.mutate("/")}
        primaryLabel="Finish setup"
        busy={finish.isPending}
        busyLabel="Finishing…"
        primaryDisabled={summary.isPending}
      />
    </div>
  );
}

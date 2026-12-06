"use client";

/**
 * Sonara Migration (Phase 38), MX: the wizard's first two stages (§54.5): where you're coming from, and connecting it
 * with the form its adapter's `auth_methods` call for (`connect.tsx`). Credentials go straight to the server's
 * encrypted credential store when the source is saved and are never kept in this page's state (MX42). The draft (a
 * plan) is saved on the server as soon as the source works, so the wizard resumes anywhere. Sources Sonara can't read,
 * or that aren't built on this server yet, are listed with their reasons, never as options. A Spotify or TIDAL sign-in
 * comes back with `?source=<type>`, which opens that type's form again.
 */
import { useQuery } from "@tanstack/react-query";
import { ChevronRight, FileUp, Plug, ShieldAlert } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import type { UUID } from "@/lib/api/types";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { type ConnectForm, connectForm } from "@/lib/migration/connect";
import type { ProviderInfo, SourceView } from "@/lib/migration/types";
import { Section } from "../shared";
import { useSourcesList } from "../use-names";
import { ConnectSource, useStartDraft } from "./connect";

/** Providers sorted into what can be connected now, what needs an administrator, and what isn't available (with why). */
export function sortProviders(items: ProviderInfo[]): { usable: ProviderInfo[]; needsAdmin: ProviderInfo[]; unavailable: ProviderInfo[] } {
  const byName = (a: ProviderInfo, b: ProviderInfo) => a.name.localeCompare(b.name);
  const connectable = (p: ProviderInfo) => p.available && connectForm(p) !== null;
  return {
    usable: items.filter((p) => connectable(p) && p.allowed).sort(byName),
    needsAdmin: items.filter((p) => connectable(p) && !p.allowed).sort(byName),
    unavailable: items
      .filter((p) => !connectable(p))
      .map((p) => (p.available ? { ...p, reason: p.reason ?? "This server offers no way to connect it from here." } : p))
      .sort(byName),
  };
}

/** Whether a source type is read from uploaded export files (no address or credential). */
export function usesUploads(p: Pick<ProviderInfo, "auth_methods">): boolean {
  return connectForm(p) === "upload";
}

const KIND_LINES: Record<ConnectForm, (p: ProviderInfo) => string> = {
  upload: (p) => `Upload ${p.export_formats.length ? p.export_formats.join(", ") : "export"} files`,
  account: () => "Your account, by its user name",
  server: () => "A whole server",
  oauth: (p) => `Your account, through your ${p.id === "tidal_api" ? "TIDAL" : "Spotify"} connection`,
  folder: () => "A folder on this server",
  storage: () => "A Sonara Storage location",
  module: () => "Added by a module",
};

function ProviderChoice({ provider, onChoose }: { provider: ProviderInfo; onChoose: () => void }) {
  return (
    <li>
      <button type="button" onClick={onChoose} className="flex w-full min-w-0 items-center gap-3 rounded-xl border bg-card p-3 text-left outline-none transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring" data-testid="provider-choice" data-provider={provider.id}>
        {usesUploads(provider) ? <FileUp className="size-4 shrink-0 text-muted-foreground" aria-hidden /> : <Plug className="size-4 shrink-0 text-muted-foreground" aria-hidden />}
        <span className="min-w-0 flex-1">
          <span className="block font-medium">{provider.name}</span>
          <span className="block text-sm text-muted-foreground">
            {KIND_LINES[connectForm(provider) ?? "server"](provider)}
            {provider.supported_versions ? ` · ${provider.supported_versions}` : ""}
          </span>
        </span>
        <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
      </button>
    </li>
  );
}

function ExistingSources({ onUse }: { onUse: (source: SourceView) => void }) {
  const sources = useSourcesList(false, false);
  const items = (sources.data?.items ?? []).filter((s) => s.state === "active");
  if (items.length === 0) return null;
  return (
    <Section id="wizard-existing" title="Or use a source you connected">
      <ul className="grid gap-2">
        {items.map((s) => (
          <li key={s.id}>
            <button type="button" onClick={() => onUse(s)} className="flex w-full min-w-0 items-center gap-3 rounded-xl border bg-card p-3 text-left outline-none transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring">
              <Plug className="size-4 text-muted-foreground" aria-hidden />
              <span className="min-w-0 flex-1 truncate font-medium">{s.name}</span>
              <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
            </button>
          </li>
        ))}
      </ul>
    </Section>
  );
}

/** The first stage: a new draft, or (with `planId`) connecting a source to a template's draft. */
export function StartMigration({ planId }: { planId?: UUID } = {}) {
  const search = useSearchParams();
  const [chosen, setChosen] = useState<string | null>(search.get("source"));
  const providers = useQuery({ queryKey: migrationKeys.providers, queryFn: migrationApi.providers });
  const start = useStartDraft(planId);
  if (providers.isPending) {
    return (
      <LoadingRegion label="Loading source types">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  }
  if (providers.isError) return <ErrorState error={providers.error} onRetry={() => void providers.refetch()} />;
  const { usable, needsAdmin, unavailable } = sortProviders(providers.data.items);
  const provider = usable.find((p) => p.id === chosen) ?? null;
  if (provider) return <ConnectSource provider={provider} planId={planId} onBack={() => setChosen(null)} />;
  return (
    <div className="grid gap-6" data-testid="wizard-start">
      <Section id="wizard-source" title="Where are you coming from?" description="Choose the app, server or export you’re migrating from. Connecting it imports nothing: you choose what to import and see a preview first.">
        {usable.length === 0 ? (
          <p className="text-sm">No source type can be connected on this server yet.</p>
        ) : (
          <ul className="grid gap-2 sm:grid-cols-2">
            {usable.map((p) => (
              <ProviderChoice key={p.id} provider={p} onChoose={() => setChosen(p.id)} />
            ))}
          </ul>
        )}
      </Section>
      <ExistingSources onUse={(source) => start.mutate({ source, name: source.name })} />
      {needsAdmin.length > 0 && (
        <Section id="wizard-admin" title="Ask an administrator">
          <ul className="grid gap-1.5 text-sm">
            {needsAdmin.map((p) => (
              <li key={p.id} className="flex items-start gap-2">
                <ShieldAlert className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
                <span>
                  <span className="font-medium">{p.name}: </span>
                  <span className="text-muted-foreground">{p.reason ?? "Only an administrator can connect a whole server."}</span>
                </span>
              </li>
            ))}
          </ul>
        </Section>
      )}
      {unavailable.length > 0 && (
        <Section id="wizard-unavailable" title="Not available" description="Sonara can’t read these, or reading them isn’t available on this server.">
          <ul className="grid gap-2 text-sm" data-testid="unavailable-providers">
            {unavailable.map((p) => (
              <li key={p.id} className="grid gap-0.5 rounded-xl border border-dashed p-3">
                <span className="font-medium">{p.name}</span>
                <span className="text-muted-foreground">{p.reason ?? "Not available."}</span>
                {p.alternative && <span>{p.alternative}</span>}
              </li>
            ))}
          </ul>
        </Section>
      )}
      <p className="text-sm text-muted-foreground">
        Already started one?{" "}
        <Link href="/migration/plans" className="underline-offset-4 hover:underline">
          Continue a saved configuration
        </Link>
        .
      </p>
    </div>
  );
}

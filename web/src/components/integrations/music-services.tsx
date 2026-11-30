"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, CheckCircle2, KeyRound, Settings2, XCircle } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { ListSkeleton, ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { servicesApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { MusicProvider } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { providerKeysId, serviceKeysHref } from "@/lib/integrations/service-keys";
import {
  capabilityLabel,
  hasServiceSettings,
  isConfigurable,
  limitedNote,
  requiresText,
  setupReason,
  unavailableReason,
  type ServiceWithSettings,
} from "@/lib/services/services";
import { formatRelativeTime } from "@/lib/utils/format";

const PROVIDERS = ["integrations", "providers"] as const;

function ProviderRow({ provider, isAdmin, onSettings }: { provider: MusicProvider; isAdmin: boolean; onSettings?: (id: ServiceWithSettings) => void }) {
  const queryClient = useQueryClient();
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => servicesApi.setEnabled(provider.id, enabled),
    onSuccess: (_d, enabled) => {
      toast.success(enabled ? `${provider.name} turned on.` : `${provider.name} turned off; it won’t be contacted.`);
      void queryClient.invalidateQueries({ queryKey: PROVIDERS });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change that.")),
  });
  const check = useMutation({
    mutationFn: () => servicesApi.check(provider.id),
    onSuccess: (r) => {
      if (r.ok) toast.success(`${provider.name} answered.`);
      else toast.error(`${provider.name}: ${r.error ?? "no answer"}`);
      void queryClient.invalidateQueries({ queryKey: PROVIDERS });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t check the service.")),
  });
  const h = provider.health ?? {};
  const switchId = `provider-${provider.id}`;
  // Jamendo without its client ID: say what it can do and what it needs, not just "not available".
  const configurable = isConfigurable(provider);
  const limited = limitedNote(provider);
  // Spotify and TIDAL keep their app, account and playlists behind a Settings button (for everyone: accounts are personal).
  const settingsId = onSettings && hasServiceSettings(provider.id) ? provider.id : null;
  const adminControls = isAdmin && (provider.available || configurable) && provider.id !== "local";
  // "Not set up" or "Limited" for want of keys (Jamendo, SoundCloud, TIDAL): administrators add them under API keys below.
  const keysId = isAdmin ? providerKeysId(provider) : null;
  return (
    <li className="grid min-w-0 gap-2 border-t py-4 first:border-t-0 first:pt-0" data-testid="music-provider">
      <div className="flex min-w-0 flex-wrap items-start gap-3">
        <div className="grid min-w-0 flex-1 basis-60 gap-0.5">
          <p className="flex flex-wrap items-center gap-2 font-medium">
            {provider.name}
            {configurable ? (
              <span className="rounded-full border border-warning/50 px-2 py-px text-[0.7rem] text-warning">Not set up</span>
            ) : !provider.available ? (
              <span className="rounded-full border px-2 py-px text-[0.7rem] text-muted-foreground">Not available</span>
            ) : limited && provider.enabled ? (
              <span className="rounded-full border border-warning/50 px-2 py-px text-[0.7rem] text-warning">Limited</span>
            ) : provider.enabled ? (
              <span className="flex items-center gap-1 text-xs font-normal text-success">
                <CheckCircle2 className="size-3.5" aria-hidden /> On
              </span>
            ) : (
              <span className="flex items-center gap-1 text-xs font-normal text-muted-foreground">
                <XCircle className="size-3.5" aria-hidden /> Turned off
              </span>
            )}
          </p>
          <p className="text-sm text-muted-foreground text-pretty">{provider.description}</p>
        </div>
        {(settingsId || adminControls || keysId) && (
          <div className="flex flex-wrap items-center gap-2">
            {keysId && (
              <Button asChild size="sm" variant="outline">
                <Link href={serviceKeysHref(keysId)} data-testid="provider-add-keys">
                  <KeyRound aria-hidden /> Add <span className="sr-only">{provider.name} </span>API keys
                </Link>
              </Button>
            )}
            {settingsId && (
              <Button size="sm" variant="outline" onClick={() => onSettings?.(settingsId)} data-testid="provider-settings">
                {/* The service's name is read out, not shown: an aria-label must contain the visible text. */}
                <Settings2 aria-hidden /> <span className="sr-only">{provider.name} </span>Settings
              </Button>
            )}
            {adminControls && (
              <>
                <Button size="sm" variant="ghost" onClick={() => check.mutate()} disabled={check.isPending || !provider.enabled || !provider.available}>
                  <Activity aria-hidden />{" "}
                  {check.isPending ? (
                    "Checking…"
                  ) : (
                    <>
                      Check <span className="sr-only">{provider.name} </span>now
                    </>
                  )}
                </Button>
                <label htmlFor={switchId} className="sr-only">
                  {`Use ${provider.name}`}
                </label>
                <Switch id={switchId} checked={provider.enabled} disabled={toggle.isPending} onCheckedChange={(v) => toggle.mutate(v)} />
              </>
            )}
          </div>
        )}
      </div>
      {provider.available || configurable ? (
        <>
          {configurable && (
            <p className="text-sm text-pretty" data-testid="provider-unavailable">
              {setupReason(provider)}
            </p>
          )}
          {limited && (
            <p className="text-sm text-pretty" data-testid="provider-limited">
              {limited}
            </p>
          )}
          {provider.capabilities.length > 0 && (
            <ul className="flex flex-wrap gap-1" aria-label={`What ${provider.name} can do`}>
              {provider.capabilities.map((c) => (
                <li key={c} className="rounded-md border px-1.5 py-px text-[0.7rem] text-muted-foreground">
                  {capabilityLabel(c)}
                </li>
              ))}
            </ul>
          )}
          {provider.requires && !configurable && <p className="text-xs text-muted-foreground">{requiresText(provider.requires)}</p>}
          {provider.terms && <p className="text-xs text-muted-foreground">{provider.terms}</p>}
          {(h.last_success_at || h.last_error || h.requests) && (
            <p className="text-xs text-muted-foreground" data-testid="provider-health">
              {h.last_success_at ? `Last answered ${formatRelativeTime(h.last_success_at)}` : "No successful request yet"}
              {typeof h.requests === "number" ? ` · ${h.requests.toLocaleString("en-US")} requests` : ""}
              {h.last_error ? ` · last error${h.last_error_at ? ` ${formatRelativeTime(h.last_error_at)}` : ""}: ${h.last_error}` : ""}
            </p>
          )}
        </>
      ) : (
        <p className="text-sm text-muted-foreground">{unavailableReason(provider)}</p>
      )}
    </li>
  );
}

/** Every music service Sonara knows, what it can do, and its health. Admins turn services on or off; Spotify's and
 * TIDAL's settings open from their row (`onSettings`). */
export function MusicServices({ onSettings }: { onSettings?: (id: ServiceWithSettings) => void }) {
  const user = useCurrentUser();
  const isAdmin = hasPermission(user, "system.manage");
  const providers = useQuery({ queryKey: PROVIDERS, queryFn: servicesApi.providers });
  const items = providers.data?.items ?? [];
  // Services that only need setting up stay with the others; those this build doesn't offer are listed apart.
  const available = items.filter((p) => p.available || isConfigurable(p));
  const unavailable = items.filter((p) => !p.available && !isConfigurable(p));
  return (
    <SettingsSection
      title="Music services"
      description="What Sonara can do with other services. Only their documented APIs are used, and your library keeps working when a service is down or turned off."
    >
      {providers.isPending ? (
        <ListSkeleton rows={4} />
      ) : providers.isError ? (
        <ErrorState error={providers.error} title="Couldn’t load the services" onRetry={() => void providers.refetch()} />
      ) : (
        <div className="grid gap-4" data-testid="music-services">
          <ul className="grid">
            {available.map((p) => (
              <ProviderRow key={p.id} provider={p} isAdmin={isAdmin} onSettings={onSettings} />
            ))}
          </ul>
          {unavailable.length > 0 && (
            <div className="grid gap-2">
              <h3 className="text-sm font-semibold">Not available</h3>
              <ul className="grid">
                {unavailable.map((p) => (
                  <ProviderRow key={p.id} provider={p} isAdmin={isAdmin} onSettings={onSettings} />
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </SettingsSection>
  );
}

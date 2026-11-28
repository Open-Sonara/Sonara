"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { MusicServices } from "./music-services";
import { IntegrationList } from "@/components/settings/integration-list";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { servicesApi, spotifyApi, systemApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { spotifyCallbackResult } from "@/lib/integrations/spotify";
import { tidalCallbackResult } from "@/lib/integrations/tidal";
import { SpotifyAccountCard } from "./spotify-account-card";
import { SpotifyAppCard } from "./spotify-app-card";
import { TidalAccountCard } from "./tidal-account-card";

const PAGE_PATH = "/settings/integrations";

/** Handles `?spotify=connected|error&message=` from the OAuth callback once, then strips the query string. */
function SpotifyCallbackHandler({ onError }: { onError: (message: string) => void }) {
  const params = useSearchParams();
  const router = useRouter();
  const queryClient = useQueryClient();
  const handled = useRef(false);
  useEffect(() => {
    const result = spotifyCallbackResult(params);
    if (!result || handled.current) return;
    handled.current = true;
    if (result.kind === "connected") {
      toast.success("Spotify connected");
      void queryClient.invalidateQueries({ queryKey: queryKeys.spotifyStatus });
      void queryClient.invalidateQueries({ queryKey: queryKeys.spotifyPlaylists });
      void queryClient.invalidateQueries({ queryKey: queryKeys.integrations });
    } else {
      onError(result.message);
    }
    router.replace(PAGE_PATH, { scroll: false });
  }, [params, router, queryClient, onError]);
  return null;
}

/** Handles `?tidal=connected|error&message=` from TIDAL's OAuth callback once, then strips the query string. */
function TidalCallbackHandler({ onError }: { onError: (message: string) => void }) {
  const params = useSearchParams();
  const router = useRouter();
  const queryClient = useQueryClient();
  const handled = useRef(false);
  useEffect(() => {
    const result = tidalCallbackResult(params);
    if (!result || handled.current) return;
    handled.current = true;
    if (result.kind === "connected") {
      toast.success("TIDAL connected");
      void queryClient.invalidateQueries({ queryKey: queryKeys.tidalStatus });
      void queryClient.invalidateQueries({ queryKey: queryKeys.tidalPlaylists });
    } else {
      onError(result.message);
    }
    router.replace(PAGE_PATH, { scroll: false });
  }, [params, router, queryClient, onError]);
  return null;
}

/** Metadata, lyrics and artwork sources and tools that aren’t music services (those are listed above). */
function OtherIntegrations() {
  const integrations = useQuery({ queryKey: queryKeys.integrations, queryFn: systemApi.integrations });
  const providers = useQuery({ queryKey: ["integrations", "providers"], queryFn: servicesApi.providers });
  const listed = new Set((providers.data?.items ?? []).map((p) => p.id));
  return (
    <SettingsSection title="Other integrations" description="Metadata, lyrics and artwork sources and tools Sonara can use.">
      {integrations.isPending ? (
        <ListSkeleton rows={3} />
      ) : integrations.isError ? (
        <ErrorState error={integrations.error} title="Couldn’t load integrations" onRetry={() => void integrations.refetch()} />
      ) : (
        <IntegrationList integrations={integrations.data.items.filter((i) => i.id !== "spotify" && i.id !== "tidal" && !listed.has(i.id))} />
      )}
    </SettingsSection>
  );
}

export function IntegrationsSettings() {
  const user = useCurrentUser();
  const isAdmin = hasPermission(user, "system.manage");
  const [callbackError, setCallbackError] = useState<string | null>(null);
  const [tidalError, setTidalError] = useState<string | null>(null);
  const status = useQuery({ queryKey: queryKeys.spotifyStatus, queryFn: spotifyApi.status });
  return (
    <div className="grid min-w-0 gap-6">
      <Suspense fallback={null}>
        <SpotifyCallbackHandler onError={setCallbackError} />
        <TidalCallbackHandler onError={setTidalError} />
      </Suspense>
      <PageIntro title="Integrations" description="Connect outside services. Your local files stay the source of truth; every integration is optional." />
      {isAdmin && <SpotifyAppCard status={status.data} />}
      <SpotifyAccountCard status={status} callbackError={callbackError} isAdmin={isAdmin} />
      <TidalAccountCard callbackError={tidalError} isAdmin={isAdmin} />
      <MusicServices />
      <OtherIntegrations />
    </div>
  );
}

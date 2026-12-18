"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { MusicServices } from "./music-services";
import { IntegrationList } from "@/components/settings/integration-list";
import { ServiceKeys, useHashScroll } from "@/components/settings/service-keys";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { serviceKeysApi, servicesApi, spotifyApi, systemApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { SERVICE_KEYS_SECTION } from "@/lib/integrations/service-keys";
import { spotifyCallbackResult } from "@/lib/integrations/spotify";
import { tidalCallbackResult } from "@/lib/integrations/tidal";
import { SCROBBLING_PATH } from "@/lib/scrobbling/scrobbling";
import { SERVICE_SETTINGS, serviceSettingsParam, type ServiceWithSettings } from "@/lib/services/services";
import { SpotifyAccountCard } from "./spotify-account-card";
import { SpotifyAppCard } from "./spotify-app-card";
import { TidalAccountCard } from "./tidal-account-card";

const PAGE_PATH = "/settings/integrations";

const SETTINGS_TEXT: Record<ServiceWithSettings, string> = {
  spotify: "Your Spotify account and the playlists to import or follow. Metadata only: songs you don’t have are found on YouTube, under the authorized-source rules.",
  tidal: "Your TIDAL account and its playlists. Metadata only: TIDAL’s audio is never streamed or downloaded.",
};

/** Opens a service's settings from `?settings=spotify|tidal` (links from other pages) once, then strips it. */
function SettingsParamHandler({ onOpen }: { onOpen: (id: ServiceWithSettings) => void }) {
  const params = useSearchParams();
  const router = useRouter();
  const handled = useRef(false);
  useEffect(() => {
    const id = serviceSettingsParam(params.get("settings"));
    if (!id || handled.current) return;
    handled.current = true;
    onOpen(id);
    router.replace(PAGE_PATH, { scroll: false });
  }, [params, router, onOpen]);
  return null;
}

/** Handles `?spotify=connected|error&message=` from the OAuth callback once, then strips the query string. */
function SpotifyCallbackHandler({ onError, onOpen }: { onError: (message: string) => void; onOpen: () => void }) {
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
    onOpen(); // back where the sign-in started: the playlists, or the reason it failed
    router.replace(PAGE_PATH, { scroll: false });
  }, [params, router, queryClient, onError, onOpen]);
  return null;
}

/** Handles `?tidal=connected|error&message=` from TIDAL's OAuth callback once, then strips the query string. */
function TidalCallbackHandler({ onError, onOpen }: { onError: (message: string) => void; onOpen: () => void }) {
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
    onOpen();
    router.replace(PAGE_PATH, { scroll: false });
  }, [params, router, queryClient, onError, onOpen]);
  return null;
}

/**
 * Administrators: every service's API keys except the single sign-on secret (on its own page). `#api-keys` and
 * `#service-keys-<id>` land here once the sections above it have loaded and stopped moving it.
 */
function ApiKeys() {
  const keys = useQuery({ queryKey: queryKeys.serviceKeys, queryFn: serviceKeysApi.get });
  const providers = useQuery({ queryKey: ["integrations", "providers"], queryFn: servicesApi.providers });
  useHashScroll(!keys.isPending && !providers.isPending);
  return (
    <SettingsSection
      id={SERVICE_KEYS_SECTION}
      className="scroll-mt-20"
      title="API keys"
      description="Your own keys for other services. Secrets are stored encrypted and never shown again. A key set in the server’s environment wins and can only be changed there. The single sign-on client secret is under Single sign-on."
    >
      <ServiceKeys exclude={["oidc"]} linkable />
    </SettingsSection>
  );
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

/** Phase 43: scrobbling has a page of its own. It sends what a person plays, so it's only for those who can play. */
function ScrobblingLink() {
  const canPlay = hasPermission(useCurrentUser(), "library.stream");
  if (!canPlay) return null;
  return (
    <SettingsSection title="Scrobbling" description="Send what you play to your ListenBrainz or Last.fm account, or to a server of your own such as Maloja.">
      <div>
        <Button asChild variant="outline" size="sm">
          <Link href={SCROBBLING_PATH}>Open scrobbling</Link>
        </Button>
      </div>
    </SettingsSection>
  );
}

export function IntegrationsSettings() {
  const user = useCurrentUser();
  const isAdmin = hasPermission(user, "system.manage");
  const [callbackError, setCallbackError] = useState<string | null>(null);
  const [tidalError, setTidalError] = useState<string | null>(null);
  const [open, setOpen] = useState<ServiceWithSettings | null>(null);
  const status = useQuery({ queryKey: queryKeys.spotifyStatus, queryFn: spotifyApi.status });
  const openSpotify = useCallback(() => setOpen("spotify"), []);
  const openTidal = useCallback(() => setOpen("tidal"), []);
  return (
    <div className="grid min-w-0 gap-6">
      <Suspense fallback={null}>
        <SettingsParamHandler onOpen={setOpen} />
        <SpotifyCallbackHandler onError={setCallbackError} onOpen={openSpotify} />
        <TidalCallbackHandler onError={setTidalError} onOpen={openTidal} />
      </Suspense>
      <PageIntro title="Integrations" description="Connect outside services. Your local files stay the source of truth; every integration is optional." />
      <MusicServices onSettings={setOpen} />
      <ScrobblingLink />
      {isAdmin && <ApiKeys />}
      <OtherIntegrations />
      <Dialog open={open !== null} onOpenChange={(o) => !o && setOpen(null)}>
        <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl" data-testid="service-settings">
          {open && (
            <>
              <DialogHeader>
                <DialogTitle>{SERVICE_SETTINGS[open]} settings</DialogTitle>
                <DialogDescription>{SETTINGS_TEXT[open]}</DialogDescription>
              </DialogHeader>
              {open === "spotify" ? (
                <>
                  {isAdmin && <SpotifyAppCard status={status.data} />}
                  <SpotifyAccountCard status={status} callbackError={callbackError} isAdmin={isAdmin} />
                </>
              ) : (
                <TidalAccountCard callbackError={tidalError} isAdmin={isAdmin} />
              )}
            </>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}

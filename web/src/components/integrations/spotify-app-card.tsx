"use client";

import { useQueryClient } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useCallback } from "react";
import { SettingsSection } from "@/components/settings/settings-section";
import { useSettingsGroup } from "@/components/settings/use-settings-group";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { queryKeys } from "@/lib/api/query-keys";
import type { IntegrationSettings, SpotifyStatus } from "@/lib/api/types";
import { validateClientId, validateRedirectUri } from "@/lib/integrations/spotify";
import type { FieldErrors } from "@/lib/utils/validation";

const DEFAULT_REDIRECT_PATH = "/api/v1/integrations/spotify/callback";

function validate(value: IntegrationSettings): FieldErrors {
  const errors: FieldErrors = {};
  const clientId = validateClientId(value.spotify_client_id ?? "");
  const redirect = validateRedirectUri(value.spotify_redirect_uri ?? "");
  if (clientId) errors.spotify_client_id = clientId;
  if (redirect) errors.spotify_redirect_uri = redirect;
  return errors;
}

/** Empty input clears the setting (null = not set / use the default). */
const toSetting = (text: string) => {
  const trimmed = text.trim();
  return trimmed ? trimmed : null;
};

const linkClass = "inline-flex items-center gap-1 font-medium text-foreground underline-offset-4 hover:underline";

/** Administrators: the Spotify developer app (client ID and redirect address). */
export function SpotifyAppCard({ status }: { status: SpotifyStatus | undefined }) {
  const queryClient = useQueryClient();
  const settings = useSettingsGroup("integrations", validate);
  const save = useCallback(async () => {
    if (await settings.save()) {
      void queryClient.invalidateQueries({ queryKey: queryKeys.spotifyStatus });
      void queryClient.invalidateQueries({ queryKey: queryKeys.integrations });
    }
  }, [queryClient, settings]);

  const redirectUri = status?.configured ? status.redirect_uri : null;

  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <SettingsSection
        id="spotify-app"
        title="Spotify app"
        description="Spotify sign-in uses a developer app that you create once for this server. Sonara only reads playlist names and track details, never audio."
        footer={
          settings.value && (
            <>
              {settings.dirty && (
                <Button type="button" variant="ghost" onClick={settings.reset}>
                  Discard changes
                </Button>
              )}
              <Button type="submit" disabled={!settings.dirty || settings.saving}>
                {settings.saving ? "Saving…" : "Save"}
              </Button>
            </>
          )
        }
      >
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-muted-foreground">Status</span>
          {status ? (
            <Badge variant={status.configured ? "default" : "secondary"} data-testid="spotify-app-status">
              {status.configured ? "Set up — users can connect" : "Not set up"}
            </Badge>
          ) : (
            <Skeleton className="h-5 w-24" />
          )}
        </div>

        <ol className="grid list-decimal gap-3 pl-5 text-sm text-muted-foreground marker:text-muted-foreground">
          <li>
            Sign in at{" "}
            <a href="https://developer.spotify.com/dashboard" target="_blank" rel="noopener noreferrer" className={linkClass}>
              developer.spotify.com <ExternalLink className="size-3" aria-hidden />
            </a>{" "}
            and create an app, choosing <span className="font-medium text-foreground">Web API</span>. Under Spotify’s 2026 rules a development-mode app
            needs its owner to have Spotify Premium, and only 5 allowed users can connect: add each person’s Spotify account under{" "}
            <span className="font-medium text-foreground">User Management</span>.
          </li>
          <li className="min-w-0">
            Add this redirect URI to the app:
            {redirectUri ? (
              <div className="mt-2 flex min-w-0 flex-wrap items-center gap-2">
                <code
                  className="min-w-0 flex-1 basis-60 break-all rounded-lg border bg-background/60 px-3 py-2 font-mono text-xs text-foreground"
                  data-testid="spotify-redirect-uri"
                >
                  {redirectUri}
                </code>
                <CopyButton value={redirectUri} label="Copy" />
              </div>
            ) : (
              <span>
                {" "}
                <code className="break-all text-foreground">{`{public URL}${DEFAULT_REDIRECT_PATH}`}</code> when Sonara’s public URL is https, otherwise{" "}
                <code className="break-all text-foreground">{`http://127.0.0.1:8080${DEFAULT_REDIRECT_PATH}`}</code> (Spotify only accepts https or loopback
                addresses). The exact address appears here once you save a client ID.
              </span>
            )}
          </li>
          <li>Paste the app’s client ID below and save. No client secret is needed (Sonara uses PKCE).</li>
          <li>Each person then connects their own Spotify account on this page.</li>
        </ol>

        {settings.query.isPending ? (
          <Skeleton className="h-32" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load integration settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          settings.value && (
            <div className="grid gap-4">
              <FormField label="Client ID" error={settings.errors.spotify_client_id} hint="32 characters, shown on the app’s page. Leave empty to turn Spotify off.">
                {(control) => (
                  <Input
                    {...control}
                    className="font-mono"
                    value={settings.value?.spotify_client_id ?? ""}
                    onChange={(e) => {
                      const next = toSetting(e.target.value);
                      settings.setDraft((c) => ({ ...c, spotify_client_id: next }));
                    }}
                    placeholder="e.g. 0123456789abcdef0123456789abcdef"
                    autoComplete="off"
                    spellCheck={false}
                  />
                )}
              </FormField>
              <FormField
                label="Redirect URI override"
                optional
                error={settings.errors.spotify_redirect_uri}
                hint="Leave empty to use the address above. Set it if Sonara is reached at another address or port. It must start with https:// or be a loopback address (http://127.0.0.1 or http://[::1])."
              >
                {(control) => (
                  <Input
                    {...control}
                    className="font-mono"
                    value={settings.value?.spotify_redirect_uri ?? ""}
                    onChange={(e) => {
                      const next = toSetting(e.target.value);
                      settings.setDraft((c) => ({ ...c, spotify_redirect_uri: next }));
                    }}
                    placeholder={`https://music.example.com${DEFAULT_REDIRECT_PATH}`}
                    inputMode="url"
                    autoComplete="off"
                    spellCheck={false}
                  />
                )}
              </FormField>
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

"use client";

/** For administrators: the `scrobbling` settings group, each switch saved at once. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { serviceKeysHref } from "@/lib/integrations/service-keys";
import { scrobblingApi, scrobblingKeys, type ScrobblingServerSettings } from "@/lib/scrobbling/scrobbling";

const SWITCHES: { name: keyof ScrobblingServerSettings; title: string; description: string }[] = [
  {
    name: "enabled",
    title: "Allow scrobbling",
    description: "Off: nothing is sent for anyone. Accounts stay connected for when you turn it back on; plays that were waiting are dropped.",
  },
  { name: "listenbrainz", title: "ListenBrainz", description: "People connect with their own user token. The server needs no key." },
  { name: "lastfm", title: "Last.fm", description: "Needs an API key and its shared secret. Last.fm makes new keys only for accounts with Last.fm Pro; a key you already have sends plays without it." },
  {
    name: "custom_servers",
    title: "People’s own servers",
    description: "People may enter the address of a server that takes plays like ListenBrainz does, such as Maloja.",
  },
  {
    name: "allow_private_networks",
    title: "Own servers on private networks",
    description: "Such an address may also be on your local network. Anyone here could then make this server contact devices on that network.",
  },
];

/** A switch that does nothing while another one is off is disabled, so the page doesn't promise what isn't so. */
function applies(name: keyof ScrobblingServerSettings, value: ScrobblingServerSettings): boolean {
  if (name === "enabled") return true;
  return value.enabled && (name !== "allow_private_networks" || value.custom_servers);
}

export function ScrobblingServer() {
  const queryClient = useQueryClient();
  const settings = useQuery({ queryKey: scrobblingKeys.settings, queryFn: scrobblingApi.settings });
  const save = useMutation({
    mutationFn: scrobblingApi.saveSettings,
    onSuccess: (saved) => {
      queryClient.setQueryData(scrobblingKeys.settings, saved);
      void queryClient.invalidateQueries({ queryKey: scrobblingKeys.all });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the setting.")),
  });
  const shown = save.isPending ? save.variables : settings.data;
  return (
    <SettingsSection
      id="scrobbling-server"
      title="For the whole server"
      description={
        <>
          What people here may connect. Last.fm’s API key and shared secret are under{" "}
          <Link href={serviceKeysHref("lastfm")} className="font-medium text-brand-text underline underline-offset-4">
            API keys
          </Link>
          .
        </>
      }
    >
      {settings.isError ? (
        <ErrorState error={settings.error} title="Couldn’t load the server’s settings" onRetry={() => void settings.refetch()} />
      ) : !shown ? (
        <Skeleton className="h-64" />
      ) : (
        <div className="divide-y" data-testid="scrobbling-server">
          {SWITCHES.map(({ name, title, description }) => (
            <SwitchRow
              key={name}
              title={title}
              description={description}
              control={(p) => (
                <Switch
                  {...p}
                  checked={shown[name]}
                  disabled={save.isPending || !applies(name, shown)}
                  onCheckedChange={(on) => save.mutate({ ...shown, [name]: on })}
                />
              )}
            />
          ))}
        </div>
      )}
    </SettingsSection>
  );
}

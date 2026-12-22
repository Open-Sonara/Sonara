"use client";

/**
 * Sonara Visualizer (Phase 44): "Lights" (`/visualizer/lights`, §59.32): your lamps with the music, and for administrators
 * the lights of this server. Somebody who may use lights sees their part; an administrator also the devices, while the
 * Visualizer or the lights are off too, so they can be set up first.
 */
import { useQuery } from "@tanstack/react-query";
import { Lightbulb, Plus } from "lucide-react";
import Link from "next/link";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { vizOff } from "@/lib/viz-app/api";
import { lightsApi, lightsKeys } from "@/lib/viz-app/lights/api";
import { useLights } from "@/lib/viz-app/lights/use-lights";
import { KIND_WORDS, lightsAbsent, STATUS_WORDS } from "@/lib/viz-app/lights/words";
import { VIZ_SERVER_SETTINGS } from "@/lib/viz-app/nav";
import { LightsMapping, LightsPower } from "./lights-controls";

export const LIGHTS_PAGE = "/visualizer/lights";

export function LightsPage() {
  const user = useCurrentUser();
  const manager = hasPermission(user, "system.manage");
  const user_ = hasPermission(user, "visualizer.use");
  return (
    <>
      <PageIntro
        title="Lights"
        description="Lamps that follow the music: WLED, Home Assistant, Philips Hue and OpenRGB. The server drives them, never more than three noticeable changes a second, never brighter than a light allows, and puts them back as they were when they’re switched off."
      />
      {user_ ? <Mine manager={manager} /> : <p className="text-sm text-muted-foreground">Using lights is for accounts that may use the Visualizer’s displays and lights. An administrator can change that.</p>}
      {manager && <Devices />}
    </>
  );
}

function Mine({ manager }: { manager: boolean }) {
  const lights = useLights();
  if (lights.isPending)
    return (
      <LoadingRegion label="Loading your lights">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  if (!lights.data) {
    if (isApiError(lights.error) && lights.error.code === "demo_restricted") return <p className="text-sm text-muted-foreground">Lights aren’t part of the demo.</p>;
    const off = vizOff(lights.error);
    if (off)
      return (
        <p className="text-sm text-muted-foreground">
          {off === "server" ? "The Visualizer is off on this server, so nobody’s lights follow the music. The lights below can be set up meanwhile." : "You turned the Visualizer off, so your lights don’t follow the music."}
        </p>
      );
    return <ErrorState error={lights.error} title="Couldn’t load your lights" onRetry={() => void lights.refetch()} />;
  }
  const answer = lights.data;
  const absent = lightsAbsent(answer);
  return (
    <>
      <SettingsSection id="mine" title="Your lights">
        <LightsPower answer={answer} />
        {absent && !answer.enabled && manager && (
          <p className="text-sm">
            <Link href={`${VIZ_SERVER_SETTINGS}#viz-lights`} className="underline underline-offset-4">
              Switch lights on in the server’s settings
            </Link>
          </p>
        )}
      </SettingsSection>
      {!absent && (
        <SettingsSection id="follow" title="How they follow the music" description="These hold for every light of yours, and for lights a workflow switches on. Lights that are on follow a change at once.">
          <LightsMapping answer={answer} />
        </SettingsSection>
      )}
    </>
  );
}

function Devices() {
  const devices = useQuery({ queryKey: lightsKeys.devices, queryFn: lightsApi.devices });
  const items = devices.data?.items ?? [];
  return (
    <SettingsSection
      id="devices"
      title="Lights of this server"
      description="Only addresses entered here are contacted; Sonara never looks for devices on the network. Keys are kept encrypted and never shown again."
      footer={
        <Button asChild>
          <Link href={`${LIGHTS_PAGE}/devices/new`}>
            <Plus aria-hidden />
            Add a light
          </Link>
        </Button>
      }
    >
      {devices.isPending ? (
        <LoadingRegion label="Loading the lights">
          <ListSkeleton rows={2} />
        </LoadingRegion>
      ) : !devices.data ? (
        <ErrorState error={devices.error} title="Couldn’t load the lights" onRetry={() => void devices.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Lightbulb} title="No lights yet" description="Add a WLED strip, Home Assistant, a Hue bridge or OpenRGB by its address in your network." />
      ) : (
        <ul className="grid gap-2" aria-label="Lights">
          {items.map((d) => (
            <li key={d.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border p-3">
              <div className="grid min-w-0 gap-1">
                <p className="flex flex-wrap items-center gap-2">
                  <span className="truncate font-medium">{d.name}</span>
                  <ToneBadge tone={d.enabled ? STATUS_WORDS[d.status].tone : "neutral"}>{d.enabled ? STATUS_WORDS[d.status].label : "Switched off"}</ToneBadge>
                  {d.in_use && <ToneBadge tone="good">In use</ToneBadge>}
                </p>
                <p className="truncate text-sm text-muted-foreground">
                  {KIND_WORDS[d.kind].label} at {d.address} · {d.zones.length === 1 ? "one zone" : `${d.zones.length} zones`} · {d.allowed === "everyone" ? "for everyone who may use lights" : d.allowed === "chosen" ? "for chosen people" : "for administrators"}
                  {d.message ? ` · ${d.message}` : ""}
                </p>
              </div>
              <Button asChild variant="outline" size="sm">
                <Link href={`${LIGHTS_PAGE}/devices/${d.id}`} aria-label={`Edit ${d.name}`}>
                  Edit
                </Link>
              </Button>
            </li>
          ))}
        </ul>
      )}
    </SettingsSection>
  );
}

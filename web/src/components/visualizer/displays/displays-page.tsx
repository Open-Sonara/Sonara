"use client";

/**
 * Sonara Visualizer (Phase 44): "Displays and overlays" (`/visualizer/displays`, §59.30): what follows your music from
 * outside right now, ending one or all of them, telling a display what to show, your overlays for streaming software, and
 * in plain words who may follow at all. Everything here is checked by the server again (`visualizer.use`, the switches).
 */
import { type UseQueryResult, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { MonitorPlay, Plus, RefreshCw, Unplug } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { SettingsSection, PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { displaysApi, displaysKeys } from "@/lib/viz-app/displays/api";
import type { Companion, DisplayChange, LivePlayer, Overlay, SessionsAnswer } from "@/lib/viz-app/displays/types";
import { basisWords, DISPLAY_PATH, overlayStateWords, sinceWords } from "@/lib/viz-app/displays/words";
import { VIZ_SERVER_SETTINGS } from "@/lib/viz-app/nav";
import type { PresetRef } from "@/lib/viz-app/types";
import { usePresets, useSaveVizSettings, useVizCapabilities, useVizSettings } from "@/lib/viz-app/use-visualizer";

export function DisplaysPage() {
  const user = useCurrentUser();
  const capabilities = useVizCapabilities();
  const sessions = useQuery({ queryKey: displaysKeys.sessions, queryFn: ({ signal }) => displaysApi.sessions(signal), refetchInterval: 15_000 });
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  return (
    <>
      <PageIntro
        title="Displays and overlays"
        description="Other screens, pages for streaming software and programs with a key can follow what you play: the picture, the song’s colors and how the sound moves. Never the music itself. Here you see who does now, and end it."
      />
      <ConnectedSection sessions={sessions} />
      <OverlaysSection allowed={capabilities.data?.overlays} />
      <WhoSection manager={hasPermission(user, "system.manage")} />
      <SettingsSection id="open-display" title="Show the picture on another screen" description="A television, a second monitor or a tablet on the shelf: open this address there and sign in. It shows what you play on your other devices, never plays a sound itself and isn’t a device you can play on.">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <code className="min-w-0 truncate rounded-md bg-muted px-2 py-1 text-sm">{`${origin}${DISPLAY_PATH}`}</code>
          <CopyButton value={`${origin}${DISPLAY_PATH}`} label="Copy the address" />
          <Button asChild variant="outline" size="sm">
            <a href={DISPLAY_PATH} target="_blank" rel="noopener">
              <MonitorPlay aria-hidden />
              Open here in a new window
            </a>
          </Button>
        </div>
      </SettingsSection>
    </>
  );
}

// --- connected now ---------------------------------------------------------------------------------------------------------

function ConnectedSection({ sessions }: { sessions: UseQueryResult<SessionsAnswer> }) {
  const queryClient = useQueryClient();
  const [confirm, setConfirm] = useState(false);
  const refresh = () => void queryClient.invalidateQueries({ queryKey: displaysKeys.sessions });
  const cutAll = useMutation({
    mutationFn: displaysApi.cutAll,
    onSuccess: (answer) => {
      toast.success(answer.ended === 1 ? "One connection ended." : `${answer.ended} connections ended.`);
      refresh();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t end them.")),
  });
  const data = sessions.data;
  const companions = data?.companions ?? [];
  return (
    <SettingsSection
      id="connected"
      title="Connected now"
      description="What follows your players this moment. Ending one disconnects it at once; a display stays dark until somebody connects it again on its screen."
      footer={
        companions.length > 0 && (
          <Button variant="destructive" onClick={() => setConfirm(true)}>
            <Unplug aria-hidden />
            End all
          </Button>
        )
      }
    >
      {sessions.isPending ? (
        <LoadingRegion label="Loading what is connected">
          <ListSkeleton rows={2} />
        </LoadingRegion>
      ) : !data ? (
        <ErrorState error={sessions.error} title="Couldn’t load what is connected" onRetry={() => void sessions.refetch()} />
      ) : (
        <div className="grid gap-5">
          <Players players={data.players} />
          {companions.length === 0 ? (
            <EmptyState icon={MonitorPlay} title="Nothing follows your music now" description="Displays, overlays and programs show up here while they’re connected." />
          ) : (
            <ul className="grid gap-3" aria-label="Connected">
              {companions.map((companion) => (
                <CompanionRow key={companion.id} companion={companion} players={data.players} onChanged={refresh} />
              ))}
            </ul>
          )}
          <p className="text-xs text-muted-foreground">
            At most {data.limits.display} displays, {data.limits.overlay} overlays and {data.limits.reader} programs at a time.
          </p>
        </div>
      )}
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="End every connection?"
        description="Every display, overlay and program that follows your music is disconnected now. Displays stay dark until they’re connected again; overlays and programs connect again by themselves while their address or key works."
        confirmLabel="End all"
        destructive
        onConfirm={() => cutAll.mutateAsync().then(() => setConfirm(false))}
      />
    </SettingsSection>
  );
}

function Players({ players }: { players: LivePlayer[] }) {
  if (!players.length) return <p className="text-sm text-muted-foreground">None of your players plays now.</p>;
  return (
    <div className="grid gap-2">
      <h3 className="text-sm font-medium">Your players</h3>
      <ul className="flex flex-wrap gap-2">
        {players.map((p) => (
          <li key={p.session} className="rounded-lg border px-3 py-2 text-sm">
            <span className="font-medium">{p.name}</span>
            <span className="text-muted-foreground">
              {" · "}
              {p.playing ? "playing" : p.online ? "paused" : "off"}
              {p.followers > 0 ? ` · followed by ${p.followers}` : ""}
              {p.playing && !p.live ? " · its page isn’t open, so only its stored analysis can be followed" : ""}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

const ROLE_WORDS: Record<Companion["role"], string> = { display: "Display", overlay: "Overlay", reader: "Program" };

function CompanionRow({ companion, players, onChanged }: { companion: Companion; players: LivePlayer[]; onChanged(): void }) {
  const [confirm, setConfirm] = useState(false);
  const [open, setOpen] = useState(false);
  const cut = useMutation({
    mutationFn: () => displaysApi.cut(companion.id),
    onSuccess: () => {
      toast.success(`${companion.name} was disconnected.`);
      onChanged();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t end it.")),
  });
  const follows = companion.session ? (players.find((p) => p.session === companion.session)?.name ?? "a player that isn’t on") : "nobody, nothing plays";
  return (
    <li className="grid gap-3 rounded-xl border p-3 sm:p-4" data-testid="companion" data-role={companion.role}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid min-w-0 gap-1">
          <p className="flex flex-wrap items-center gap-2">
            <span className="truncate font-medium">{companion.name}</span>
            <ToneBadge tone="neutral">{ROLE_WORDS[companion.role]}</ToneBadge>
            {companion.basis && <ToneBadge tone={companion.basis === "measured" ? "good" : "neutral"}>{basisWords(companion.basis)}</ToneBadge>}
          </p>
          <p className="text-sm text-muted-foreground">
            Follows {companion.automatic ? `whatever plays (now ${follows})` : follows}
            {companion.same_browser ? " · in the player’s own browser" : ""} · connected {sinceWords(companion.since)}
          </p>
          {companion.role === "reader" && companion.api_key_id && (
            <p className="text-sm text-muted-foreground">
              With an API key of yours.{" "}
              <Link href="/settings/developer" className="underline underline-offset-4">
                Your API keys
              </Link>
            </p>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          {companion.role === "display" && (
            <Button variant="outline" size="sm" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
              {open ? "Done" : "Change"}
            </Button>
          )}
          <Button variant="outline" size="sm" onClick={() => setConfirm(true)}>
            <Unplug aria-hidden />
            End
          </Button>
        </div>
      </div>
      {open && companion.role === "display" && <DisplayControls companion={companion} players={players} onChanged={onChanged} />}
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title={`End ${companion.name}?`}
        description={companion.role === "display" ? "It’s disconnected now and stays dark until somebody connects it again on its screen." : "It’s disconnected now. It may connect again by itself while its address or key works; take that back to stop it for good."}
        confirmLabel="End it"
        destructive
        onConfirm={() => cut.mutateAsync().then(() => setConfirm(false))}
      />
    </li>
  );
}

const AUTO = "auto";
const PLAYER = "player";

function DisplayControls({ companion, players, onChanged }: { companion: Companion; players: LivePlayer[]; onChanged(): void }) {
  const [name, setName] = useState(companion.name);
  const [brightness, setBrightness] = useState(1);
  const presets = usePresets({ flashing: "mild", limit: 100 });
  const list = presets.data?.pages.flatMap((p) => p.items) ?? [];
  const change = useMutation({
    mutationFn: (body: DisplayChange) => displaysApi.change(companion.id, body),
    onSuccess: () => onChanged(),
    onError: (error) => toast.error(errorMessage(error, "The display didn’t take that.")),
  });
  const id = `display-${companion.id}`;
  return (
    <div className="grid gap-4 border-t pt-3 sm:grid-cols-2">
      <form
        className="grid gap-1.5"
        onSubmit={(e) => {
          e.preventDefault();
          const clean = name.replace(/\s+/g, " ").trim();
          if (clean && clean !== companion.name) change.mutate({ name: clean.slice(0, 60) });
        }}
      >
        <label htmlFor={`${id}-name`} className="text-sm font-medium">
          Name
        </label>
        <div className="flex gap-2">
          <Input id={`${id}-name`} value={name} maxLength={60} onChange={(e) => setName(e.target.value)} />
          <Button type="submit" variant="outline" disabled={change.isPending}>
            Rename
          </Button>
        </div>
      </form>
      <div className="grid gap-1.5">
        <label htmlFor={`${id}-follow`} className="text-sm font-medium">
          Follows
        </label>
        <Select value={companion.automatic ? AUTO : (companion.session ?? AUTO)} onValueChange={(v) => change.mutate({ session: v === AUTO ? null : v })}>
          <SelectTrigger id={`${id}-follow`} className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={AUTO}>Whatever plays</SelectItem>
            {players.map((p) => (
              <SelectItem key={p.session} value={p.session}>
                {p.name}
              </SelectItem>
            ))}
            {!companion.automatic && companion.session && !players.some((p) => p.session === companion.session) && <SelectItem value={companion.session}>A player that isn’t on</SelectItem>}
          </SelectContent>
        </Select>
      </div>
      <div className="grid gap-1.5">
        <label htmlFor={`${id}-preset`} className="text-sm font-medium">
          Picture
        </label>
        <Select value={companion.preset_ref && list.some((p) => p.ref === companion.preset_ref) ? companion.preset_ref : PLAYER} onValueChange={(v) => change.mutate({ preset_ref: v === PLAYER ? null : (v as PresetRef) })}>
          <SelectTrigger id={`${id}-preset`} className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={PLAYER}>What the player shows (or its own)</SelectItem>
            {list.map((p) => (
              <SelectItem key={p.ref} value={p.ref}>
                {p.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <p className="text-xs text-muted-foreground">Presets that flash strongly aren’t offered: a display is seen by others.</p>
      </div>
      <div className="grid gap-1.5">
        <label htmlFor={`${id}-brightness`} className="text-sm font-medium">
          Brightness
        </label>
        <div className="flex items-center gap-3">
          <Slider
            id={`${id}-brightness`}
            min={0.1}
            max={1}
            step={0.05}
            value={[brightness]}
            onValueChange={([v]) => setBrightness(v)}
            onValueCommit={([v]) => change.mutate({ brightness: v })}
            thumbProps={{ "aria-label": "Brightness", "aria-valuetext": `${Math.round(brightness * 100)} %` }}
          />
          <span className="w-12 text-right text-sm tabular-nums">{Math.round(brightness * 100)} %</span>
        </div>
      </div>
      <div className="sm:col-span-2">
        <Button variant="outline" size="sm" onClick={() => change.mutate({ reload: true })} disabled={change.isPending}>
          <RefreshCw aria-hidden />
          Load it again
        </Button>
      </div>
    </div>
  );
}

// --- overlays ---------------------------------------------------------------------------------------------------------------

function OverlaysSection({ allowed }: { allowed: boolean | undefined }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const overlays = useQuery({ queryKey: displaysKeys.overlays, queryFn: displaysApi.overlays });
  const create = useMutation({
    mutationFn: () => displaysApi.createOverlay({ name: `Overlay ${(overlays.data?.items.length ?? 0) + 1}` }),
    onSuccess: (made) => {
      void queryClient.invalidateQueries({ queryKey: displaysKeys.overlays });
      router.push(`/visualizer/displays/overlays/${made.id}`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t make an overlay.")),
  });
  const items = overlays.data?.items ?? [];
  const full = overlays.data ? items.length >= overlays.data.limit : false;
  return (
    <SettingsSection
      id="overlays"
      title="Overlays for streaming software"
      description="A see-through page for OBS or Streamlabs with the picture and what plays, as far as you let it be shown. Whoever has its address sees it: give it only to your streaming software."
      footer={
        <Button onClick={() => create.mutate()} disabled={create.isPending || full || allowed === false} title={full ? `At most ${overlays.data?.limit} overlays.` : undefined}>
          <Plus aria-hidden />
          New overlay
        </Button>
      }
    >
      {allowed === false && <p className="text-sm text-muted-foreground">Overlays are switched off now: by the server, by you below, or in recovery mode. The ones you have stay, and work again once they’re switched on.</p>}
      {overlays.isPending ? (
        <LoadingRegion label="Loading your overlays">
          <ListSkeleton rows={2} />
        </LoadingRegion>
      ) : !overlays.data ? (
        <ErrorState error={overlays.error} title="Couldn’t load your overlays" onRetry={() => void overlays.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={MonitorPlay} title="No overlays yet" description="Make one, place what it shows, and add its address to your streaming software as a browser source." />
      ) : (
        <ul className="grid gap-2" aria-label="Your overlays">
          {items.map((overlay) => (
            <OverlayRow key={overlay.id} overlay={overlay} />
          ))}
        </ul>
      )}
    </SettingsSection>
  );
}

function OverlayRow({ overlay }: { overlay: Overlay }) {
  const state = overlayStateWords(overlay);
  return (
    <li className="flex flex-wrap items-center justify-between gap-3 rounded-xl border p-3">
      <div className="grid min-w-0 gap-1">
        <p className="flex flex-wrap items-center gap-2">
          <span className="truncate font-medium">{overlay.name}</span>
          <ToneBadge tone={state.tone}>{state.label}</ToneBadge>
        </p>
        <p className="text-sm text-muted-foreground">
          {overlay.options.width} × {overlay.options.height}, {overlay.options.fps} frames a second
          {overlay.connected > 0 ? ` · open on ${overlay.connected === 1 ? "one page" : `${overlay.connected} pages`} now` : ""}
          {state.detail ? ` · ${state.detail}` : ""}
        </p>
      </div>
      <Button asChild variant="outline" size="sm">
        <Link href={`/visualizer/displays/overlays/${overlay.id}`} aria-label={`Edit ${overlay.name}`}>
          Edit
        </Link>
      </Button>
    </li>
  );
}

// --- who may follow ---------------------------------------------------------------------------------------------------------

function WhoSection({ manager }: { manager: boolean }) {
  const settings = useVizSettings();
  const capabilities = useVizCapabilities();
  const save = useSaveVizSettings();
  const privacy = settings.data?.settings.privacy;
  const caps = capabilities.data;
  const set = (key: "displays" | "overlays" | "waveform_to_apps", value: boolean) =>
    save.mutate({ privacy: { [key]: value } }, { onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")) });
  const serverNote = (on: boolean | undefined, what: string) =>
    on === false ? (
      <span className="mt-1 block">
        {what} {manager ? <Link href={VIZ_SERVER_SETTINGS} className="underline underline-offset-4">Server settings</Link> : "An administrator can change that."}
      </span>
    ) : null;
  if (!privacy) return null;
  return (
    <SettingsSection id="who" title="Who may follow your music" description="What you allow here holds for every device of yours. Your own screens are never held back; overlays and programs get nothing while a private session runs.">
      <SwitchRow
        className="py-0"
        title="Other screens may follow my player"
        description={
          <>
            Displays where you’re signed in show the picture of what you play.
            {privacy.displays && serverNote(caps?.displays, "This server doesn’t allow displays now.")}
          </>
        }
        control={(p) => <Switch {...p} checked={privacy.displays} disabled={save.isPending} onCheckedChange={(v) => set("displays", v)} />}
      />
      <SwitchRow
        className="py-0"
        title="Overlays for streaming software"
        description={
          <>
            Pages opened with an overlay’s secret address show what you choose of it, to everybody who watches your stream.
            {privacy.overlays && serverNote(caps?.overlays, "This server doesn’t allow overlays now.")}
          </>
        }
        control={(p) => <Switch {...p} checked={privacy.overlays} disabled={save.isPending} onCheckedChange={(v) => set("overlays", v)} />}
      />
      <SwitchRow
        className="py-0"
        title="Programs with an API key get the sound’s waveform"
        description={
          <>
            Programs you gave a key with “Read the visualizer” (lights, LED strips) always get the levels, bands and beats. With this they also get the waveform: the shape of the sound, a few
            hundred numbers a frame, never the music.{" "}
            <Link href="/settings/developer" className="underline underline-offset-4">
              Your API keys
            </Link>
            {serverNote(caps?.external_streams, "This server doesn’t let programs follow now.")}
          </>
        }
        control={(p) => <Switch {...p} checked={privacy.waveform_to_apps} disabled={save.isPending} onCheckedChange={(v) => set("waveform_to_apps", v)} />}
      />
    </SettingsSection>
  );
}

"use client";

/**
 * Sonara Visualizer (Phase 44): adding and changing a light (administrators, `/visualizer/lights/devices/new` and
 * `/visualizer/lights/devices/[id]`): its kind and address, pairing a Hue bridge, trusting a certificate of its own, what
 * Sonara found there, zones, how bright at most, who may use it, checking, a test, its status and last error. Only the
 * server contacts a light, only at the address entered, and only when somebody asks here (or a session runs).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PasswordInput } from "@/components/ui/password-field";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { usersApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { vizKeys } from "@/lib/viz-app/keys";
import { lightsApi, lightsKeys } from "@/lib/viz-app/lights/api";
import type { Band, LightDevice, LightDeviceBody, LightFound, LightKind, LightLooked, LightPaired, LightZone, Side } from "@/lib/viz-app/lights/types";
import { KIND_WORDS, KINDS, plainHttp, STATUS_WORDS } from "@/lib/viz-app/lights/words";
import { LIGHTS_PAGE } from "./lights-page";

const SIDES: Record<Side, string> = { left: "Left", center: "Middle", right: "Right" };
const BANDS: Record<Band, string> = { all: "Any part (dealt out in order)", bass: "Bass", mid: "Middle", treble: "Treble" };

function BackLink() {
  return (
    <Link href={`${LIGHTS_PAGE}#devices`} className="inline-flex w-fit items-center gap-1 rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
      <ArrowLeft aria-hidden className="size-4" />
      Lights
    </Link>
  );
}

const problem = (error: unknown, fallback: string) => {
  if (isApiError(error) && error.code === "conflict" && error.details?.reason === "recovery") return "The server is in recovery mode: no light is contacted.";
  if (isApiError(error) && error.status === 429) return "That was asked a lot in a short time. Try again in a minute.";
  return errorMessage(error, fallback);
};

// --- what was found ---------------------------------------------------------------------------------------------------------

function FoundSummary({ found }: { found: LightFound }) {
  return (
    <div className="grid gap-2 rounded-xl border p-3 text-sm" data-testid="light-found">
      <p>
        <span className="font-medium">{found.name}</span>
        <span className="text-muted-foreground">
          {" · "}
          {found.model}
          {found.identity ? ` · ${found.identity}` : ""} · up to {Math.round(found.updates_per_s)} changes a second
        </span>
      </p>
      {found.targets.length > 0 && (
        <p className="text-muted-foreground">
          {found.targets.length === 1 ? "One part to light: " : `${found.targets.length} parts to light: `}
          {found.targets.map((t) => `${t.name}${t.leds > 1 ? ` (${t.leds} LEDs)` : ""}${t.color ? "" : ", white only"}`).join("; ")}
        </p>
      )}
      {found.notes.map((n) => (
        <p key={n.code} className="text-muted-foreground">
          {n.message}
        </p>
      ))}
    </div>
  );
}

function LookedProblem({ looked }: { looked: LightLooked }) {
  if (looked.ok || !looked.error) return null;
  return (
    <p role="alert" className="text-sm text-destructive">
      {looked.error.message}
    </p>
  );
}

/** "Is this yours?" for a certificate nobody trusts yet (Home Assistant over https, a Hue bridge Signify didn't sign). */
function TrustCertificate({ fingerprint, bridge, bridgeId, onTrust }: { fingerprint: string; bridge?: boolean; bridgeId?: string | null; onTrust(): void }) {
  return (
    <div className="grid gap-2 rounded-xl border border-amber-500/40 bg-amber-500/5 p-3 text-sm" data-testid="light-certificate">
      <p className="font-medium">{bridge ? "Is this your bridge?" : "Is this your Home Assistant?"}</p>
      <p className="text-muted-foreground">
        {bridge ? (
          <>
            Signify didn’t sign its certificate, so Sonara doesn’t trust it by itself. Bridges with current software have a signed one: this may be a very old bridge, or another device in your network answering in its place.{" "}
            {bridgeId && (
              <>
                The id it gives, <span className="font-mono text-foreground">{bridgeId}</span>, comes from that same certificate, so an id that matches the bridge’s label proves nothing.{" "}
              </>
            )}
          </>
        ) : (
          "It has a certificate of its own, which nobody vouches for. "
        )}
        Its certificate fingerprint is <span className="font-mono break-all text-foreground">{fingerprint}</span>.
      </p>
      <p className="text-muted-foreground">
        To be sure it’s yours, read the fingerprint from another computer in the same network and compare, for example with{" "}
        <span className="font-mono break-all text-foreground">openssl s_client -connect {"<address>"}:{bridge ? "443" : "<port>"} | openssl x509 -noout -fingerprint -sha256</span>.
      </p>
      <Button variant="outline" size="sm" className="w-fit" onClick={onTrust}>
        Yes, it’s mine
      </Button>
    </div>
  );
}

// --- zones ------------------------------------------------------------------------------------------------------------------

function ZonesEditor({ zones, found, onChange }: { zones: LightZone[]; found: LightFound | null; onChange(zones: LightZone[]): void }) {
  const id = useId();
  const targets = found?.targets ?? [];
  const known = new Map(targets.map((t) => [t.id, t.name]));
  const free = targets.filter((t) => !zones.some((z) => z.targets.includes(t.id)));
  const set = (i: number, change: Partial<LightZone>) => onChange(zones.map((z, j) => (j === i ? { ...z, ...change } : z)));
  const nextId = () => {
    for (let n = zones.length + 1; ; n += 1) if (!zones.some((z) => z.id === `zone-${n}`)) return `zone-${n}`;
  };
  return (
    <div className="grid gap-3">
      {zones.length === 0 && <p className="text-sm text-muted-foreground">No zones: the light has nothing to show. Check it to see what it has, then add a zone.</p>}
      {zones.map((zone, i) => (
        <fieldset key={zone.id} className="grid gap-3 rounded-xl border p-3">
          <legend className="px-1 text-sm font-medium">{zone.name || `Zone ${i + 1}`}</legend>
          <div className="grid gap-3 sm:grid-cols-3">
            <FormField label="Name">{(p) => <Input {...p} value={zone.name} maxLength={60} onChange={(e) => set(i, { name: e.target.value })} />}</FormField>
            <FormField label="Where it is">
              {(p) => (
                <Select value={zone.side} onValueChange={(v) => set(i, { side: v as Side })}>
                  <SelectTrigger {...p} className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {(Object.keys(SIDES) as Side[]).map((s) => (
                      <SelectItem key={s} value={s}>
                        {SIDES[s]}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
            </FormField>
            <FormField label="Follows">
              {(p) => (
                <Select value={zone.band} onValueChange={(v) => set(i, { band: v as Band })}>
                  <SelectTrigger {...p} className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {(Object.keys(BANDS) as Band[]).map((b) => (
                      <SelectItem key={b} value={b}>
                        {BANDS[b]}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
            </FormField>
          </div>
          <div className="grid gap-1.5">
            <p className="text-xs font-medium text-muted-foreground">Parts it lights</p>
            <div className="flex flex-wrap gap-x-4 gap-y-2">
              {[...new Set([...zone.targets, ...targets.map((t) => t.id)])].map((target) => (
                <label key={target} className="flex items-center gap-2 text-sm">
                  <Checkbox
                    id={`${id}-${zone.id}-${target}`}
                    checked={zone.targets.includes(target)}
                    onCheckedChange={(v) => set(i, { targets: v === true ? [...zone.targets, target] : zone.targets.filter((t) => t !== target) })}
                  />
                  {known.get(target) ?? target}
                </label>
              ))}
            </div>
            {zone.targets.length === 0 && <p className="text-xs text-destructive">A zone needs at least one part.</p>}
          </div>
          <Button variant="ghost" size="sm" className="w-fit" onClick={() => onChange(zones.filter((_, j) => j !== i))}>
            <Trash2 aria-hidden />
            Remove zone
          </Button>
        </fieldset>
      ))}
      <Button
        variant="outline"
        className="w-fit"
        disabled={targets.length === 0}
        title={targets.length === 0 ? "Check the light first: then its parts are known." : undefined}
        onClick={() => onChange([...zones, { id: nextId(), name: `Zone ${zones.length + 1}`, targets: (free.length ? free : targets).slice(0, 1).map((t) => t.id), side: "center", band: "all" }])}
      >
        <Plus aria-hidden />
        Add a zone
      </Button>
      {found && found.suggested_zones.length > 0 && JSON.stringify(found.suggested_zones) !== JSON.stringify(zones) && (
        <Button variant="ghost" size="sm" className="w-fit" onClick={() => onChange(found.suggested_zones)}>
          Use the zones Sonara suggests ({found.suggested_zones.length})
        </Button>
      )}
    </div>
  );
}

// --- who and how --------------------------------------------------------------------------------------------------------------

interface Behavior {
  max_brightness: number;
  pulse: boolean;
  mode: "live" | "calm";
  gamma: boolean;
  allowed: LightDevice["allowed"];
  allowed_users: UUID[];
  enabled: boolean;
}

function BehaviorFields({ kind, value, onChange }: { kind: LightKind; value: Behavior; onChange(change: Partial<Behavior>): void }) {
  const id = useId();
  const users = useQuery({ queryKey: ["users", "for-lights"], queryFn: () => usersApi.list({ limit: 100 }), enabled: value.allowed === "chosen" });
  return (
    <>
      <FormField label="Brightest" hint={`${Math.round(value.max_brightness * 100)} %: nobody gets it brighter.`}>
        {(p) => (
          <Slider
            id={p.id}
            min={0.05}
            max={1}
            step={0.05}
            value={[value.max_brightness]}
            onValueChange={([v]) => onChange({ max_brightness: v })}
            thumbProps={{ "aria-label": "Brightest", "aria-valuetext": `${Math.round(value.max_brightness * 100)} %`, "aria-describedby": p["aria-describedby"] }}
          />
        )}
      </FormField>
      <SwitchRow className="py-0" title="May pulse with the beat" description="Off: it never follows single beats, whatever somebody chooses." control={(p) => <Switch {...p} checked={value.pulse} onCheckedChange={(v) => onChange({ pulse: v })} />} />
      {kind === "wled" && (
        <FormField label="How WLED is driven" hint="Live: Sonara sends the colors many times a second. Calm: a few changes a second over its normal interface, for slow networks.">
          {(p) => (
            <Select value={value.mode} onValueChange={(v) => onChange({ mode: v as Behavior["mode"] })}>
              <SelectTrigger {...p} className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="live">Live</SelectItem>
                <SelectItem value="calm">Calm</SelectItem>
              </SelectContent>
            </Select>
          )}
        </FormField>
      )}
      {(kind === "wled" || kind === "openrgb") && (
        <SwitchRow className="py-0" title="Correct the colors (gamma)" description="LEDs look right to the eye. Switch it off when the device corrects them itself." control={(p) => <Switch {...p} checked={value.gamma} onCheckedChange={(v) => onChange({ gamma: v })} />} />
      )}
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">Who may use it</legend>
        <RadioGroup value={value.allowed} onValueChange={(v) => onChange({ allowed: v as Behavior["allowed"] })} className="grid gap-2">
          {(
            [
              ["admins", "Administrators", "Only those who manage this server."],
              ["everyone", "Everyone who may use lights", "Accounts with the Visualizer’s displays and lights."],
              ["chosen", "Chosen people", "Only those ticked below (administrators always)."],
            ] as const
          ).map(([key, title, help]) => (
            <Label key={key} htmlFor={`${id}-${key}`} className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5">
              <RadioGroupItem id={`${id}-${key}`} value={key} className="mt-0.5" />
              <span className="grid gap-0.5">
                <span className="text-sm font-medium">{title}</span>
                <span className="text-xs text-muted-foreground">{help}</span>
              </span>
            </Label>
          ))}
        </RadioGroup>
        {value.allowed === "chosen" &&
          (users.data ? (
            <div className="grid gap-2 pt-1" role="group" aria-label="Chosen people">
              {users.data.items.map((u) => (
                <label key={u.id} className="flex items-center gap-2 text-sm">
                  <Checkbox checked={value.allowed_users.includes(u.id)} onCheckedChange={(v) => onChange({ allowed_users: v === true ? [...value.allowed_users, u.id] : value.allowed_users.filter((x) => x !== u.id) })} />
                  {u.display_name || u.username}
                </label>
              ))}
            </div>
          ) : users.isError ? (
            <p className="text-sm text-destructive">The accounts couldn’t be listed.</p>
          ) : (
            <p className="text-sm text-muted-foreground">Loading the accounts…</p>
          ))}
      </fieldset>
      <SwitchRow className="py-0" title="Switched on" description="Off: it stays in the list and nothing is sent to it." control={(p) => <Switch {...p} checked={value.enabled} onCheckedChange={(v) => onChange({ enabled: v })} />} />
    </>
  );
}

// --- the address, with pairing and certificates -------------------------------------------------------------------------------

interface Reach {
  kind: LightKind;
  address: string;
  credentials: string;
  /** A certificate the administrator said is theirs (PEM), sent with every call. */
  certificate: string | null;
  /** Hue: the pairing to save the light with. */
  pairing: string | null;
}

function ReachFields({ reach, onChange, keepsKey, editing }: { reach: Reach; onChange(change: Partial<Reach>): void; keepsKey?: boolean; editing?: boolean }) {
  const [paired, setPaired] = useState<LightPaired | null>(null);
  const pair = useMutation({
    mutationFn: () => lightsApi.pair({ address: reach.address.trim(), ...(reach.certificate ? { certificate: reach.certificate } : {}) }),
    onSuccess: (answer) => {
      setPaired(answer);
      if (answer.state === "paired" && answer.pairing) onChange({ pairing: answer.pairing });
    },
    onError: (error) => toast.error(problem(error, "Couldn’t reach the bridge.")),
  });
  const kind = reach.kind;
  return (
    <>
      <FormField label="Address" hint={kind === "hue" ? "The bridge’s address in your network." : kind === "home_assistant" ? "In your network, or elsewhere with https://." : "In your own network."}>
        {(p) => <Input {...p} value={reach.address} maxLength={300} placeholder={KIND_WORDS[kind].address} autoComplete="off" spellCheck={false} onChange={(e) => onChange({ address: e.target.value, pairing: null, certificate: null })} />}
      </FormField>
      {plainHttp(kind, reach.address) && (
        <p className="text-sm text-amber-700 dark:text-amber-300">At this address the token travels unencrypted over your network: an address without https:// is reached over http. Use https:// where Home Assistant has it.</p>
      )}
      {kind === "home_assistant" && (
        <FormField
          label="Long-lived access token"
          hint={keepsKey ? "Kept, and never shown again. Enter a new one to replace it; a new address needs it again." : "Make one in Home Assistant under your profile, Security. It’s kept encrypted and never shown again."}
        >
          {(p) => <PasswordInput {...p} value={reach.credentials} onChange={(v) => onChange({ credentials: v })} autoComplete="new-password" />}
        </FormField>
      )}
      {kind === "hue" && (
        <div className="grid gap-2">
          {reach.pairing ? (
            <p className="text-sm text-muted-foreground">Paired with the bridge. Save the light within 15 minutes, or pair again.</p>
          ) : editing && keepsKey ? (
            <p className="text-sm text-muted-foreground">Paired. Pair again only for another bridge or address.</p>
          ) : null}
          {paired?.state === "press_button" && <p className="text-sm">Press the round button on the bridge, then choose “Pair” again within 30 seconds.</p>}
          {paired?.state === "paired" && paired.verified === false && paired.bridge_id && (
            <p className="text-sm text-muted-foreground">
              An older bridge with a certificate of its own, <span className="font-mono text-foreground">{paired.bridge_id}</span>: from now on Sonara talks only to the bridge with the certificate you accepted.
            </p>
          )}
          {paired?.state === "failed" && paired.error?.code === "certificate_unknown" && paired.certificate && !reach.certificate && (
            <TrustCertificate fingerprint={paired.certificate.fingerprint} bridge bridgeId={paired.bridge_id} onTrust={() => onChange({ certificate: paired.certificate!.pem })} />
          )}
          {paired?.state === "failed" && paired.error?.code === "certificate_unknown" && reach.certificate && !reach.pairing && (
            <p role="status" className="text-sm">
              Trusted for this bridge. Press its round button, then choose “Pair” again.
            </p>
          )}
          {paired?.state === "failed" && paired.error && paired.error.code !== "certificate_unknown" && (
            <p role="alert" className="text-sm text-destructive">
              {paired.error.message}
            </p>
          )}
          <Button variant="outline" className="w-fit" disabled={!reach.address.trim() || pair.isPending} onClick={() => pair.mutate()}>
            {pair.isPending ? "Asking the bridge…" : "Pair"}
          </Button>
        </div>
      )}
    </>
  );
}

// --- a new light ------------------------------------------------------------------------------------------------------------

const DEFAULT_BEHAVIOR: Behavior = { max_brightness: 0.8, pulse: true, mode: "live", gamma: true, allowed: "admins", allowed_users: [], enabled: true };

export function NewLightPage() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const id = useId();
  const [reach, setReach] = useState<Reach>({ kind: "wled", address: "", credentials: "", certificate: null, pairing: null });
  const [looked, setLooked] = useState<LightLooked | null>(null);
  const [name, setName] = useState("");
  const [zones, setZones] = useState<LightZone[]>([]);
  const [behavior, setBehavior] = useState<Behavior>(DEFAULT_BEHAVIOR);
  const look = () => ({
    kind: reach.kind,
    address: reach.address.trim(),
    ...(reach.credentials ? { credentials: reach.credentials } : {}),
    ...(reach.pairing ? { pairing: reach.pairing } : {}),
    ...(reach.certificate ? { certificate: reach.certificate } : {}),
    ...(reach.kind === "wled" ? { mode: behavior.mode } : {}),
    ...(reach.kind === "wled" || reach.kind === "openrgb" ? { gamma: behavior.gamma } : {}),
  });
  const probe = useMutation({
    mutationFn: () => lightsApi.probe(look()),
    onSuccess: (answer) => {
      setLooked(answer);
      if (answer.found) {
        if (!name.trim()) setName(answer.found.name.slice(0, 60));
        if (!zones.length) setZones(answer.found.suggested_zones);
      }
    },
    onError: (error) => toast.error(problem(error, "Couldn’t look at that address.")),
  });
  const create = useMutation({
    mutationFn: () => lightsApi.create({ ...look(), name: name.trim(), zones, ...behavior }),
    onSuccess: (made) => {
      void queryClient.invalidateQueries({ queryKey: vizKeys.lights });
      toast.success(`${made.name} was added. Check it once to see that it answers.`);
      router.push(`${LIGHTS_PAGE}/devices/${made.id}`);
    },
    onError: (error) => {
      if (isApiError(error) && error.details?.reason === "exists" && typeof error.details.light_id === "string") toast.error("That light is in the list already.", { action: { label: "Open it", onClick: () => router.push(`${LIGHTS_PAGE}/devices/${error.details!.light_id}`) } });
      else toast.error(problem(error, "Couldn’t add the light."));
    },
  });
  const needsPairing = reach.kind === "hue" && !reach.pairing;
  const ready = Boolean(reach.address.trim()) && !needsPairing && (reach.kind !== "home_assistant" || reach.credentials.trim());
  return (
    <div className="grid min-w-0 gap-6">
      <BackLink />
      <h2 className="text-lg font-semibold tracking-tight">Add a light</h2>
      <SettingsSection id="kind" title="What it is">
        <RadioGroup
          value={reach.kind}
          onValueChange={(v) => {
            setReach({ kind: v as LightKind, address: "", credentials: "", certificate: null, pairing: null });
            setLooked(null);
            setZones([]);
          }}
          className="grid gap-2 sm:grid-cols-2"
          aria-label="Kind of light"
        >
          {KINDS.map((k) => (
            <Label key={k} htmlFor={`${id}-${k}`} className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5">
              <RadioGroupItem id={`${id}-${k}`} value={k} className="mt-0.5" />
              <span className="grid gap-0.5">
                <span className="text-sm font-medium">{KIND_WORDS[k].label}</span>
                <span className="text-xs text-muted-foreground">{KIND_WORDS[k].help}</span>
              </span>
            </Label>
          ))}
        </RadioGroup>
      </SettingsSection>
      <SettingsSection id="where" title="Where it is" description="Sonara asks the light what it has; nothing on it changes.">
        <ReachFields
          reach={reach}
          onChange={(change) => {
            setReach((r) => ({ ...r, ...change }));
            if ("address" in change || "credentials" in change) setLooked(null);
          }}
        />
        <Button variant="outline" className="w-fit" disabled={!ready || probe.isPending} onClick={() => probe.mutate()}>
          {probe.isPending ? "Looking…" : "Look at it"}
        </Button>
        {looked && <LookedProblem looked={looked} />}
        {looked?.error?.code === "certificate_unknown" && looked.certificate && !reach.certificate && (
          <TrustCertificate
            fingerprint={looked.certificate.fingerprint}
            onTrust={() => {
              setReach((r) => ({ ...r, certificate: looked.certificate!.pem }));
              toast.info("Trusted for this light. Look at it again.");
            }}
          />
        )}
        {looked?.found && <FoundSummary found={looked.found} />}
      </SettingsSection>
      {looked?.ok && (
        <>
          <SettingsSection id="zones" title="Zones" description="Lamps that are lit together, where they are, and what of the sound they follow.">
            <FormField label="Name">{(p) => <Input {...p} value={name} maxLength={60} onChange={(e) => setName(e.target.value)} />}</FormField>
            <ZonesEditor zones={zones} found={looked.found} onChange={setZones} />
          </SettingsSection>
          <SettingsSection
            id="how"
            title="How and for whom"
            footer={
              <Button disabled={!name.trim() || zones.some((z) => !z.targets.length || !z.name.trim()) || create.isPending} onClick={() => create.mutate()}>
                {create.isPending ? "Adding…" : "Add the light"}
              </Button>
            }
          >
            <BehaviorFields kind={reach.kind} value={behavior} onChange={(change) => setBehavior((b) => ({ ...b, ...change }))} />
          </SettingsSection>
        </>
      )}
    </div>
  );
}

// --- a light that's there -----------------------------------------------------------------------------------------------------

export function LightDevicePage({ id }: { id: UUID }) {
  const device = useQuery({ queryKey: lightsKeys.device(id), queryFn: () => lightsApi.device(id) });
  if (device.isPending)
    return (
      <LoadingRegion label="Loading the light">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (!device.data)
    return (
      <div className="grid gap-4">
        <BackLink />
        <ErrorState error={device.error} title={isApiError(device.error) && device.error.status === 404 ? "This light isn’t there any more" : "Couldn’t load the light"} onRetry={() => void device.refetch()} />
      </div>
    );
  return <DeviceEditor key={device.data.updated_at} device={device.data} />;
}

function DeviceEditor({ device }: { device: LightDevice }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [name, setName] = useState(device.name);
  const [reach, setReach] = useState<Reach>({ kind: device.kind, address: device.address, credentials: "", certificate: null, pairing: null });
  const [zones, setZones] = useState<LightZone[]>(device.zones);
  const [behavior, setBehavior] = useState<Behavior>({
    max_brightness: device.max_brightness,
    pulse: device.pulse,
    mode: device.mode,
    gamma: device.gamma,
    allowed: device.allowed,
    allowed_users: device.allowed_users,
    enabled: device.enabled,
  });
  const [found, setFound] = useState<LightFound | null>(null);
  const [checked, setChecked] = useState<LightLooked | null>(null);
  const [confirm, setConfirm] = useState(false);
  const show = (saved: LightDevice) => {
    queryClient.setQueryData(lightsKeys.device(saved.id), saved);
    void queryClient.invalidateQueries({ queryKey: vizKeys.lights });
  };
  const body = (): LightDeviceBody => {
    const out: LightDeviceBody = {};
    if (name.trim() !== device.name) out.name = name.trim();
    if (reach.address.trim() !== device.address) out.address = reach.address.trim();
    if (reach.credentials) out.credentials = reach.credentials;
    if (reach.certificate) out.certificate = reach.certificate;
    if (reach.pairing) out.pairing = reach.pairing;
    if (JSON.stringify(zones) !== JSON.stringify(device.zones)) out.zones = zones;
    for (const key of Object.keys(behavior) as (keyof Behavior)[]) if (JSON.stringify(behavior[key]) !== JSON.stringify(device[key])) Object.assign(out, { [key]: behavior[key] });
    return out;
  };
  const changes = body();
  const dirty = Object.keys(changes).length > 0;
  const save = useMutation({
    mutationFn: () => lightsApi.save(device.id, changes),
    onSuccess: (saved) => {
      show(saved);
      toast.success("Saved.");
    },
    onError: (error) => toast.error(isApiError(error) && error.fields.credentials ? "Home Assistant at another address needs its token again." : problem(error, "Couldn’t save the light.")),
  });
  const check = useMutation({
    mutationFn: () => lightsApi.check(device.id),
    onSuccess: (answer) => {
      setChecked(answer);
      if (answer.found) setFound(answer.found);
      show(answer.light);
    },
    onError: (error) => toast.error(problem(error, "Couldn’t check the light.")),
  });
  const test = useMutation({
    mutationFn: () => lightsApi.test(device.id),
    onSuccess: (answer) => {
      show(answer.light);
      if (answer.ok) toast.success("Three seconds of colors, then it went back as it was.");
      else toast.error(answer.error?.message ?? "The test didn’t work.");
    },
    onError: (error) =>
      toast.error(isApiError(error) && error.details?.reason === "in_use" ? "Somebody’s music has it now: test it later." : isApiError(error) && error.details?.reason === "no_zones" ? "It has no zones to test." : problem(error, "Couldn’t test the light.")),
  });
  const remove = useMutation({
    mutationFn: () => lightsApi.remove(device.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: vizKeys.lights });
      toast.success(`${device.name} was removed. Sessions that used it put it back first.`);
      router.push(`${LIGHTS_PAGE}#devices`);
    },
    onError: (error) => toast.error(problem(error, "Couldn’t remove the light.")),
  });
  const status = STATUS_WORDS[device.status];
  return (
    <div className="grid min-w-0 gap-6">
      <BackLink />
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="grid gap-1">
          <h2 className="flex flex-wrap items-center gap-2 text-lg font-semibold tracking-tight">
            {device.name}
            <ToneBadge tone={device.enabled ? status.tone : "neutral"}>{device.enabled ? status.label : "Switched off"}</ToneBadge>
            {device.in_use && <ToneBadge tone="good">In use</ToneBadge>}
          </h2>
          <p className="text-sm text-muted-foreground">
            {KIND_WORDS[device.kind].label}
            {device.bridge_id ? ` · bridge ${device.bridge_id}` : ""}
            {device.checked_at ? ` · checked ${new Date(device.checked_at).toLocaleString()}` : " · not checked yet"}
            {device.failures > 0 ? ` · ${device.failures === 1 ? "one failure" : `${device.failures} failures`} in a row` : ""}
          </p>
          {(device.message || device.last_error) && (
            <p className="text-sm" data-testid="light-last-error">
              {device.message ?? "It failed the last time."}
              {device.last_error && <span className="text-muted-foreground"> ({device.last_error})</span>}
            </p>
          )}
          {device.to_be_put_back && <p className="text-sm text-muted-foreground">It still has to be put back as it was; Sonara tries again.</p>}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" disabled={check.isPending} onClick={() => check.mutate()}>
            {check.isPending ? "Checking…" : "Check"}
          </Button>
          <Button variant="outline" disabled={test.isPending || !device.zones.length || !device.enabled} onClick={() => test.mutate()}>
            {test.isPending ? "Testing (three seconds)…" : "Test"}
          </Button>
        </div>
      </div>
      {checked && <LookedProblem looked={checked} />}
      {found && <FoundSummary found={found} />}

      <SettingsSection id="where" title="Where it is">
        <FormField label="Name">{(p) => <Input {...p} value={name} maxLength={60} onChange={(e) => setName(e.target.value)} />}</FormField>
        <ReachFields reach={reach} onChange={(change) => setReach((r) => ({ ...r, ...change }))} keepsKey={device.has_credentials} editing />
        {device.certificate && (
          <p className="text-sm text-muted-foreground">
            Trusts the certificate <span className="font-mono break-all">{device.certificate.fingerprint}</span>
            {device.certificate.expires_at ? `, valid until ${new Date(device.certificate.expires_at).toLocaleDateString()}` : ""}.
          </p>
        )}
      </SettingsSection>
      <SettingsSection id="zones" title="Zones" description={found ? undefined : "Check the light to see the parts it has now."}>
        <ZonesEditor zones={zones} found={found} onChange={setZones} />
      </SettingsSection>
      <SettingsSection
        id="how"
        title="How and for whom"
        footer={
          <>
            <Button variant="destructive" onClick={() => setConfirm(true)}>
              <Trash2 aria-hidden />
              Remove
            </Button>
            <Button disabled={!dirty || save.isPending || zones.some((z) => !z.targets.length || !z.name.trim())} onClick={() => save.mutate()}>
              {save.isPending ? "Saving…" : "Save"}
            </Button>
          </>
        }
      >
        <BehaviorFields kind={device.kind} value={behavior} onChange={(change) => setBehavior((b) => ({ ...b, ...change }))} />
      </SettingsSection>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title={`Remove ${device.name}?`}
        description="It’s put back as it was first, where somebody’s music has it, and Sonara forgets its address and key."
        confirmLabel="Remove"
        destructive
        onConfirm={() => remove.mutateAsync()}
      />
    </div>
  );
}

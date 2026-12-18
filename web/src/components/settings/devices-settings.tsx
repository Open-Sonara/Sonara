"use client";

import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { ChevronDown, KeyRound, Pencil, Trash2 } from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { DeviceIcon } from "@/components/connect/device-picker";
import { InsightsLink } from "@/components/insights/insights-link";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { useFocusReturn } from "@/components/ui/use-focus-return";
import { devicesApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { reregisterThisDevice } from "@/components/connect/connect-bridge";
import { queryKeys } from "@/lib/api/query-keys";
import type { Device, DeviceType, ItemList, ServerStreamingQuality } from "@/lib/api/types";
import { QUALITY_LABELS } from "@/lib/player/quality";
import { useAuth, useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { formatDate, formatRelativeTime } from "@/lib/utils/format";
import { useConnectStore } from "@/stores/connect-store";
import { groupDevices } from "@/lib/connect/device-groups";
import { PageIntro, SettingsSection } from "./settings-section";
import { useDeviceWords } from "@/lib/desktop/use-device-words";

const NAME_MAX = 64;

const TYPE_LABELS: Record<DeviceType, string> = {
  browser: "Browser",
  desktop: "Desktop app",
  mobile: "Phone",
  tablet: "Tablet",
  tv: "TV",
  speaker: "Speaker",
  other: "Device",
};

const OVERRIDES: ServerStreamingQuality[] = ["original", "lossless", "high", "standard", "data_saver"];

/** The listed devices, and with them the hidden ones, after one of them changed (`null`: it was removed). */
function putDevice(queryClient: QueryClient, id: string, saved: Device | null) {
  for (const key of [queryKeys.devices, queryKeys.devicesAll])
    queryClient.setQueryData<ItemList<Device>>(key, (old) =>
      old ? { items: old.items.flatMap((d) => (d.id === id ? (saved ? [saved] : []) : [d])) } : old,
    );
}

type Editable = Pick<Device, "id" | "name" | "group_name">;

/** A device's name and group. `aboutGroups`: what a group is good for where this is open; `onSaved`: when other lists hold it, too. */
export function EditDeviceDialog({ device, groups, onOpenChange, aboutGroups = "Devices in the same group are listed together here.", onSaved }: { device: Editable | null; groups: string[]; onOpenChange: (open: boolean) => void; aboutGroups?: string; onSaved?: () => void }) {
  const focus = useFocusReturn();
  return (
    <Dialog open={Boolean(device)} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md" {...focus}>
        {device && <EditForm key={device.id} device={device} groups={groups} aboutGroups={aboutGroups} onSaved={onSaved} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function EditForm({ device, groups, aboutGroups, onSaved, onDone }: { device: Editable; groups: string[]; aboutGroups: string; onSaved?: () => void; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(device.name);
  const [group, setGroup] = useState(device.group_name ?? "");
  const [error, setError] = useState<string | null>(null);
  const [groupError, setGroupError] = useState<string | null>(null);
  const known = useId();
  const save = useMutation({
    mutationFn: (value: { name: string; group_name: string | null }) => devicesApi.update(device.id, value),
    onSuccess: (saved) => {
      putDevice(queryClient, saved.id, saved);
      toast.success("Device saved");
      onSaved?.();
      onDone();
    },
    onError: (e) => setError(errorMessage(e, "Couldn’t save the device.")),
  });
  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        const value = name.trim();
        const inGroup = group.trim();
        const tooLong = `Use at most ${NAME_MAX} characters.`;
        setError(!value ? "Give the device a name." : value.length > NAME_MAX ? tooLong : null);
        setGroupError(inGroup.length > NAME_MAX ? tooLong : null);
        if (!value || value.length > NAME_MAX || inGroup.length > NAME_MAX) return;
        save.mutate({ name: value, group_name: inGroup || null });
      }}
    >
      <DialogHeader>
        <DialogTitle>Edit device</DialogTitle>
        <DialogDescription>The name shows in the device menu on all your devices. {aboutGroups}</DialogDescription>
      </DialogHeader>
      <FormField label="Name" error={error}>
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={NAME_MAX + 10} />}
      </FormField>
      <FormField label="Group" optional hint="For example Living room or Work." error={groupError}>
        {(control) => <Input {...control} value={group} onChange={(e) => setGroup(e.target.value)} list={known} autoComplete="off" maxLength={NAME_MAX + 10} />}
      </FormField>
      <datalist id={known}>
        {groups.map((g) => (
          <option key={g} value={g} />
        ))}
      </datalist>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={save.isPending}>
          {save.isPending ? "Saving…" : "Save"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function DeviceItem({
  device,
  isThis,
  defaultLabel,
  onEdit,
  onRemove,
}: {
  device: Device;
  isThis: boolean;
  defaultLabel: string;
  onEdit: () => void;
  onRemove: () => void;
}) {
  const queryClient = useQueryClient();
  const quality = useMutation({
    mutationFn: ({ remote, value }: { remote: boolean; value: ServerStreamingQuality | null }) =>
      devicesApi.update(device.id, remote ? { remote_quality_override: value } : { quality_override: value }),
    onSuccess: (saved) => {
      putDevice(queryClient, saved.id, saved);
      void queryClient.invalidateQueries({ queryKey: queryKeys.streamInfoAll });
      toast.success(`Streaming quality for ${saved.name} saved. It applies from the next track.`);
    },
    onError: (e) => {
      if (isThis && isApiError(e) && e.status === 404) reregisterThisDevice();
      toast.error(errorMessage(e, "Couldn’t save the streaming quality."));
    },
  });
  const options = [
    { value: "default", label: `Use my default (${defaultLabel})` },
    ...OVERRIDES.map((q) => ({ value: q, label: QUALITY_LABELS[q] })),
  ];
  const remoteOptions = [
    { value: "default", label: device.quality_override ? `Same as on local networks (${QUALITY_LABELS[device.quality_override]})` : "Use my remote default" },
    ...OVERRIDES.map((q) => ({ value: q, label: QUALITY_LABELS[q] })),
  ];
  const client = [device.client_name, device.client_version].filter(Boolean).join(" ");
  return (
    <li className="grid gap-3 rounded-xl border bg-background/40 p-3 @xl:grid-cols-[minmax(0,1fr)_minmax(0,14rem)] @xl:items-center" data-testid="device-row" data-device-id={device.id}>
      <div className="flex min-w-0 items-start gap-3">
        <DeviceIcon type={device.device_type} className="mt-0.5 size-5 shrink-0 text-muted-foreground" />
        <div className="grid min-w-0 gap-0.5">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="min-w-0 truncate text-sm font-medium" title={device.name}>
              {device.name}
            </span>
            {isThis && <Badge>This device</Badge>}
            {device.active && <Badge variant="secondary">Playing</Badge>}
          </div>
          <span className="text-xs text-muted-foreground">
            {[TYPE_LABELS[device.device_type] ?? "Device", client || null].filter(Boolean).join(" · ")}
          </span>
          <span className="text-xs text-muted-foreground">
            {device.online ? "Online now" : device.last_active_at ? `Last seen ${formatRelativeTime(device.last_active_at)}` : "Never connected"} · added{" "}
            {formatDate(device.created_at)}
          </span>
          <div className="-ml-2.5 mt-1 flex flex-wrap gap-1">
            <Button variant="ghost" size="sm" onClick={onEdit} aria-label={`Edit ${device.name}`}>
              <Pencil aria-hidden /> Edit
            </Button>
            {!isThis && (
              <Button variant="ghost" size="sm" onClick={onRemove} aria-label={`Remove ${device.name}`} className="text-destructive hover:text-destructive">
                <Trash2 aria-hidden /> Remove
              </Button>
            )}
          </div>
        </div>
      </div>
      <div className="grid min-w-0 gap-3">
        <FormField label="Streaming quality" className="min-w-0">
          {(control) => (
            <SelectField
              {...control}
              value={device.quality_override ?? "default"}
              onValueChange={(v) => quality.mutate({ remote: false, value: v === "default" ? null : (v as ServerStreamingQuality) })}
              options={options}
              disabled={quality.isPending}
            />
          )}
        </FormField>
        <FormField label="On remote connections" className="min-w-0">
          {(control) => (
            <SelectField
              {...control}
              value={device.remote_quality_override ?? "default"}
              onValueChange={(v) => quality.mutate({ remote: true, value: v === "default" ? null : (v as ServerStreamingQuality) })}
              options={remoteOptions}
              disabled={quality.isPending}
            />
          )}
        </FormField>
      </div>
    </li>
  );
}

export function DevicesSettingsPage() {
  const user = useCurrentUser();
  const { preferences } = useAuth();
  const queryClient = useQueryClient();
  const deviceId = useConnectStore((s) => s.deviceId);
  const canStream = hasPermission(user, "library.stream");
  const devices = useQuery({ queryKey: queryKeys.devices, queryFn: devicesApi.list, enabled: canStream });
  const all = useQuery({ queryKey: queryKeys.devicesAll, queryFn: devicesApi.listAll, enabled: canStream });
  const [editing, setEditing] = useState<Device | null>(null);
  const [removing, setRemoving] = useState<Device | null>(null);
  const words = useDeviceWords();

  if (!canStream) {
    return <EmptyState icon={KeyRound} title="You don’t have access to this page" description="Devices are for accounts that can stream music." />;
  }

  const remove = async (device: Device) => {
    try {
      await devicesApi.remove(device.id);
      putDevice(queryClient, device.id, null);
      toast.success(`${device.name} removed`);
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t remove the device."));
      throw error;
    }
  };

  const pref = preferences?.streaming_quality ?? "original";
  const defaultLabel = pref === "custom" && preferences?.custom_bitrate_kbps ? `Custom, ${preferences.custom_bitrate_kbps} kbps` : QUALITY_LABELS[pref];
  const items = devices.data ? [...devices.data.items].sort((a, b) => Number(b.id === deviceId) - Number(a.id === deviceId)) : [];
  const listed = new Set(items.map((d) => d.id));
  // One that came back since the second list was read is in the first one already.
  const hidden = devices.data ? (all.data?.items ?? []).filter((d) => d.hidden && !listed.has(d.id)) : [];
  const groups = groupDevices(items);
  const groupNames = [...new Set([...items, ...hidden].flatMap((d) => d.group_name ?? []))].sort((a, b) => a.localeCompare(b));
  const row = (device: Device) => (
    <DeviceItem
      key={device.id}
      device={device}
      isThis={device.id === deviceId}
      defaultLabel={defaultLabel}
      onEdit={() => setEditing(device)}
      onRemove={() => setRemoving(device)}
    />
  );

  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro
        title="Devices"
        description="Every browser or app you play music on. Your devices see each other, so you can move playback between them from the device menu in the player."
        actions={<InsightsLink page="devices" />}
      />
      <SettingsSection
        title="Your devices"
        description="A device can stream at its own quality, for example Data saver on your phone. Otherwise it uses your default from Playback settings."
      >
        {devices.isPending ? (
          <ListSkeleton rows={3} />
        ) : devices.isError ? (
          <ErrorState error={devices.error} title="Couldn’t load your devices" onRetry={() => void devices.refetch()} />
        ) : items.length === 0 ? (
          <p className="text-sm text-muted-foreground">No devices yet. {words.title} registers itself once the player connects.</p>
        ) : (
          <div className="grid gap-4">
            {groups.map((group) => (
              <div key={group.name ?? ""} className="grid gap-2">
                {groups.length > 1 || group.name ? <h3 className="text-sm font-semibold">{group.name ?? "Not in a group"}</h3> : null}
                <ul className="@container grid gap-2" aria-label={group.name ? `Devices in ${group.name}` : "Devices"}>
                  {group.devices.map(row)}
                </ul>
              </div>
            ))}
            {hidden.length > 0 && (
              <Collapsible className="rounded-xl border" data-testid="hidden-devices">
                <CollapsibleTrigger className="group flex min-h-11 w-full items-center gap-2 rounded-xl px-3 py-2.5 text-left text-sm font-medium outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring">
                  <ChevronDown className="size-4 shrink-0 transition-transform group-data-[state=closed]:-rotate-90 motion-reduce:transition-none" aria-hidden />
                  Not used for a long time ({hidden.length})
                </CollapsibleTrigger>
                <CollapsibleContent className="grid gap-3 border-t p-3">
                  <p className="text-sm text-muted-foreground">
                    The device menu shows your 50 most recent devices. These are kept for your statistics, and come back when you use them again.
                  </p>
                  <ul className="@container grid gap-2" aria-label="Devices not used for a long time">
                    {hidden.map(row)}
                  </ul>
                </CollapsibleContent>
              </Collapsible>
            )}
          </div>
        )}
      </SettingsSection>
      <EditDeviceDialog device={editing} groups={groupNames} onOpenChange={(open) => !open && setEditing(null)} />
      <ConfirmDialog
        open={Boolean(removing)}
        onOpenChange={(open) => !open && setRemoving(null)}
        title="Remove this device?"
        description={`${removing?.name ?? "The device"} disappears from your devices. If Sonara is open on it, it disconnects and registers again as a new device.`}
        confirmLabel="Remove device"
        destructive
        onConfirm={() => (removing ? remove(removing) : undefined)}
      />
    </div>
  );
}

"use client";

import { useMutation } from "@tanstack/react-query";
import { Check, Laptop, Monitor, MonitorSpeaker, Smartphone, Speaker, Tablet, Tv, WifiOff, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { errorMessage } from "@/lib/api/errors";
import { useDeviceWords } from "@/lib/desktop/use-device-words";
import type { Device, DeviceType } from "@/lib/api/types";
import { formatRelativeTime } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { FollowingNow } from "@/components/visualizer/displays/following-now";
import { useConnectStore } from "@/stores/connect-store";
import { usePlayerStore } from "@/stores/player-store";
import { transferPlayback } from "./connect-bridge";
import { useRemoteDevice, useRemoteState } from "./use-remote";

const DEVICE_ICONS: Record<DeviceType, LucideIcon> = {
  browser: Laptop,
  desktop: Monitor,
  mobile: Smartphone,
  tablet: Tablet,
  tv: Tv,
  speaker: Speaker,
  other: MonitorSpeaker,
};

export function DeviceIcon({ type, className }: { type: DeviceType; className?: string }) {
  const Icon = DEVICE_ICONS[type] ?? MonitorSpeaker;
  return <Icon className={className} aria-hidden />;
}

function linkMessage(status: string, problem: string | null): string | null {
  switch (status) {
    case "registering":
    case "connecting":
      return "Connecting to your other devices…";
    case "retrying":
      return "Not connected right now. Trying again shortly.";
    case "unavailable":
      return problem ?? "Connect isn’t available.";
    default:
      return null;
  }
}

/** Hands playback over: report where this device is first, so the other one continues from here. */
function useTransfer(onDone: () => void) {
  return useMutation({
    mutationFn: (device: Device) => transferPlayback(device.id),
    onSuccess: onDone,
    onError: (error, device) => toast.error(errorMessage(error, `Couldn’t move playback to ${device.name}.`)),
  });
}

/** The trigger's look: the same icon button as the player's other controls, with the one active style. */
function triggerClass(size: "sm" | "md", active: boolean) {
  return cn(
    "relative grid shrink-0 place-items-center rounded-full text-muted-foreground outline-none transition-colors duration-150 hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring data-[state=open]:bg-accent",
    size === "sm" ? "size-8" : "size-9",
    active && "text-brand-text hover:text-brand-text",
  );
}

/** Lists this listener's devices; picking one moves playback there (Sonara Connect). */
export function DevicePicker({ size = "sm" }: { size?: "sm" | "md" }) {
  const status = useConnectStore((s) => s.status);
  const remote = useRemoteDevice();
  const [open, setOpen] = useState(false);
  if (status === "off") return null;
  const label = remote ? `Playing on ${remote.name}. Choose a device` : "Choose a device to play on";
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button type="button" aria-label={label} title={remote ? `Playing on ${remote.name}` : "Devices"} data-testid="device-picker" data-status={status} className={triggerClass(size, Boolean(remote))}>
          {status === "retrying" || status === "unavailable" ? <WifiOff className="size-4" aria-hidden /> : <MonitorSpeaker className="size-4" aria-hidden />}
          {remote && <span aria-hidden className="absolute bottom-0.5 left-1/2 size-1 -translate-x-1/2 rounded-full bg-brand" />}
        </button>
      </PopoverTrigger>
      {/* Scrolls within the space Radix reports, so a long device list never runs off-screen. */}
      <PopoverContent
        align="end"
        side="top"
        collisionPadding={8}
        className="flex max-h-(--radix-popover-content-available-height) w-[min(20rem,calc(100vw-2rem))] flex-col gap-2 overflow-y-auto overscroll-contain p-2"
        data-testid="device-popover"
      >
        <DevicePanel onDone={() => setOpen(false)} />
      </PopoverContent>
    </Popover>
  );
}

/** The device list itself (also shown in the player bar's "More" when the Devices button doesn't fit). */
export function DevicePanel({ onDone }: { onDone: () => void }) {
  const status = useConnectStore((s) => s.status);
  const problem = useConnectStore((s) => s.problem);
  const devices = useConnectStore((s) => s.devices);
  const deviceId = useConnectStore((s) => s.deviceId);
  const localPlaying = usePlayerStore((s) => s.isPlaying);
  const remote = useRemoteDevice();
  const remoteState = useRemoteState();
  const transfer = useTransfer(onDone);
  const words = useDeviceWords();
  if (status === "off") return null;

  const connected = status === "connected";
  const self = devices.find((d) => d.id === deviceId) ?? null;
  const others = devices
    .filter((d) => d.id !== deviceId)
    .sort((a, b) => Number(b.online) - Number(a.online) || (b.last_active_at ?? "").localeCompare(a.last_active_at ?? ""));
  const message = linkMessage(status, problem);

  return (
    <>
      <p className="px-2 pt-1 text-sm font-semibold">Play on</p>
      {message && (
        <p className="px-2 text-xs text-muted-foreground" role="status">
          {message}
        </p>
      )}
      <ul className="grid gap-0.5" aria-label="Your devices">
        <DeviceRow
          key="self"
          icon={self?.device_type ?? (words.desktop ? "desktop" : "browser")}
          title={words.title}
          subtitle={self?.name ?? "Registering…"}
          state={remote ? "Available" : localPlaying ? "Playing" : "Ready"}
          current={!remote}
          selectable={Boolean(remote && connected && deviceId)}
          pending={transfer.isPending && transfer.variables?.id === deviceId}
          onSelect={() => self && transfer.mutate(self)}
          testId="device-option-self"
        />
        {others.map((d) => {
          const isActive = remote?.id === d.id;
          const state = !d.online
            ? d.last_active_at
              ? `Offline · seen ${formatRelativeTime(d.last_active_at)}`
              : "Offline"
            : isActive
              ? remoteState?.playing
                ? "Playing"
                : "Paused"
              : "Available";
          return (
            <DeviceRow
              key={d.id}
              icon={d.device_type}
              title={d.name}
              subtitle={[d.client_name, d.client_version].filter(Boolean).join(" ") || null}
              state={state}
              current={isActive}
              selectable={connected && d.online && !isActive}
              offline={!d.online}
              pending={transfer.isPending && transfer.variables?.id === d.id}
              onSelect={() => transfer.mutate(d)}
              testId="device-option"
              deviceId={d.id}
            />
          );
        })}
      </ul>
      {others.length === 0 && connected && (
        <p className="px-2 text-xs text-muted-foreground">Open Sonara on another device, signed in as you, and it shows up here.</p>
      )}
      {others.some((d) => !d.online) && (
        <p className="px-2 text-xs text-muted-foreground">Offline devices can’t play until Sonara is open on them.</p>
      )}
      <FollowingNow onDone={onDone} />
      <Link
        href="/settings/devices"
        onClick={onDone}
        className="rounded-md px-2 py-1.5 text-xs font-medium text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
      >
        Manage devices
      </Link>
    </>
  );
}

function DeviceRow({
  icon,
  title,
  subtitle,
  state,
  current,
  selectable,
  offline = false,
  pending,
  onSelect,
  testId,
  deviceId,
}: {
  icon: DeviceType;
  title: string;
  subtitle: string | null;
  state: string;
  current: boolean;
  selectable: boolean;
  offline?: boolean;
  pending: boolean;
  onSelect: () => void;
  testId: string;
  deviceId?: string;
}) {
  const content = (
    <>
      <DeviceIcon type={icon} className={cn("size-5 shrink-0", current ? "text-brand-text" : "text-muted-foreground")} />
      <span className="grid min-w-0 flex-1 text-left">
        <span className={cn("truncate text-sm font-medium", current && "text-brand-text")}>{title}</span>
        <span className="truncate text-xs text-muted-foreground">
          {pending ? "Moving playback…" : state}
          {subtitle && ` · ${subtitle}`}
        </span>
      </span>
      {current && <Check className="size-4 shrink-0 text-brand-text" aria-hidden />}
    </>
  );
  const base = "flex w-full min-w-0 items-center gap-3 rounded-lg px-2 py-2";
  return (
    <li>
      {selectable ? (
        <button
          type="button"
          onClick={onSelect}
          disabled={pending}
          className={cn(base, "outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60")}
          data-testid={testId}
          data-device-id={deviceId}
          aria-label={`Play on ${title}`}
        >
          {content}
        </button>
      ) : (
        <div
          className={cn(base, offline && "opacity-60")}
          data-testid={testId}
          data-device-id={deviceId}
          aria-current={current ? "true" : undefined}
          aria-disabled={offline || undefined}
        >
          {content}
        </div>
      )}
    </li>
  );
}

/** "Playing on {device}" while another device holds playback. */
export function RemoteBanner({ className }: { className?: string }) {
  const remote = useRemoteDevice();
  if (!remote) return null;
  return (
    <p
      className={cn("flex items-center justify-center gap-1.5 bg-brand px-3 py-1 text-xs font-medium text-brand-foreground", className)}
      data-testid="connect-remote-banner"
      role="status"
    >
      <DeviceIcon type={remote.device_type} className="size-3.5 shrink-0" />
      <span className="truncate">Playing on {remote.name}</span>
    </p>
  );
}

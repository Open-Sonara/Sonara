import { CheckCircle2, CircleSlash, XCircle } from "lucide-react";
import Link from "next/link";
import { ToneBadge } from "@/components/ui/tone-badge";
import type { RootHealth } from "@/lib/api/types";
import { HEALTH_LABELS, flavorLabel, healthTone, isRemoteRoot } from "@/lib/storage/location-display";
import type { RootStorage } from "@/lib/storage/types";
import { formatBytes } from "@/lib/utils/format";
import { cn } from "@/lib/utils";

function Check({ ok, label, neutral }: { ok: boolean; label: string; neutral?: boolean }) {
  const Icon = ok ? CheckCircle2 : neutral ? CircleSlash : XCircle;
  return (
    <span className={cn("inline-flex items-center gap-1 text-xs", ok ? "text-foreground" : neutral ? "text-muted-foreground" : "text-destructive")}>
      <Icon className={cn("size-3.5", ok && "text-success")} aria-hidden />
      <span>
        {label}
        <span className="sr-only">: {ok ? "yes" : "no"}</span>
      </span>
    </span>
  );
}

/** Exists / readable / writable / free space for a library root. */
export function RootHealthSummary({ health, readOnly }: { health: RootHealth; readOnly?: boolean }) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <Check ok={health.exists} label="Exists" />
      <Check ok={health.readable} label="Readable" />
      <Check ok={health.writable} label={readOnly ? "Writable (not used: read-only)" : "Writable"} neutral={readOnly} />
      {health.free_bytes != null && (
        <span className="text-xs text-muted-foreground">
          {formatBytes(health.free_bytes)} free
          {health.total_bytes != null && ` of ${formatBytes(health.total_bytes)}`}
        </span>
      )}
    </div>
  );
}

export function rootHealthProblem(health: RootHealth): string | null {
  if (!health.exists) return "The folder doesn’t exist (is the volume mounted?).";
  if (!health.readable) return "Sonara can’t read this folder. Check permissions for the container user.";
  return null;
}

/**
 * Phase 31: where a library folder is stored, as a badge: on this server, or remote with the provider type, the location
 * and its health. With `linkLocation` the location name links to its storage page (for people with storage.manage).
 */
export function RootStorageSummary({ root, linkLocation = false }: { root: { path: string; storage?: RootStorage | null }; linkLocation?: boolean }) {
  const s = root.storage;
  if (!s) return null;
  const remote = isRemoteRoot(root);
  const name = linkLocation ? (
    <Link href={`/settings/storage/locations/${encodeURIComponent(s.location_id)}`} className="font-medium text-foreground underline-offset-4 hover:underline">
      {s.location_name}
    </Link>
  ) : (
    <span className="font-medium text-foreground">{s.location_name}</span>
  );
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground" data-testid="root-storage">
      <ToneBadge tone="neutral">{remote ? `Remote · ${flavorLabel(s.kind, s.flavor)}` : s.flavor === "disk" ? "On this server" : `On this server · ${flavorLabel(s.kind, s.flavor)}`}</ToneBadge>
      {remote && <span className="min-w-0 break-words">Stored in {name}</span>}
      {(remote || s.health_status !== "unknown") && <ToneBadge tone={healthTone(s.health_status)}>{HEALTH_LABELS[s.health_status] ?? s.health_status}</ToneBadge>}
    </div>
  );
}

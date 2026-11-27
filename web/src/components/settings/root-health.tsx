import { CheckCircle2, CircleSlash, XCircle } from "lucide-react";
import type { RootHealth } from "@/lib/api/types";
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

"use client";

import { Lock, LockOpen } from "lucide-react";
import { useId, type ReactNode } from "react";
import { Label } from "@/components/ui/label";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { FieldControlProps } from "@/components/ui/form-field";
import type { MetadataField } from "@/lib/api/types";
import { lockDescription, sourceBadge, type SourceTone } from "@/lib/metadata/sources";
import { cn } from "@/lib/utils";

const TONE: Record<SourceTone, string> = {
  edited: "border-brand/40 bg-brand/10 text-brand-text",
  tags: "border-border bg-muted/60 text-muted-foreground",
  inferred: "border-warning/40 bg-warning/10 text-warning",
  provider: "border-border bg-background text-muted-foreground",
};

export function SourceBadge({ field, className }: { field: Pick<MetadataField, "source"> | undefined; className?: string }) {
  const badge = sourceBadge(field);
  if (!badge) return null;
  return (
    <span className={cn("inline-flex h-5 shrink-0 items-center rounded-full border px-1.5 text-[0.65rem] font-medium", TONE[badge.tone], className)} data-testid="source-badge">
      {badge.label}
    </span>
  );
}

/**
 * Lock toggle for one field. `willLock` shows the lock as pending when the
 * value was edited (editing locks the field on save).
 */
export function LockToggle({
  locked,
  willLock = false,
  onToggle,
  fieldLabel,
  disabled,
}: {
  locked: boolean;
  willLock?: boolean;
  onToggle: () => void;
  fieldLabel: string;
  disabled?: boolean;
}) {
  const shown = locked || willLock;
  const description = lockDescription(locked, willLock && !locked);
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          onClick={onToggle}
          disabled={disabled || willLock}
          aria-pressed={shown}
          aria-label={`${shown ? "Unlock" : "Lock"} ${fieldLabel}`}
          data-testid="lock-toggle"
          data-locked={shown || undefined}
          className={cn(
            "grid size-6 shrink-0 place-items-center rounded-md outline-none transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-default",
            shown ? "text-brand-text hover:bg-brand/10" : "text-muted-foreground hover:bg-accent hover:text-foreground",
            willLock && !locked && "opacity-70",
          )}
        >
          {shown ? <Lock className="size-3.5" aria-hidden /> : <LockOpen className="size-3.5" aria-hidden />}
        </button>
      </TooltipTrigger>
      <TooltipContent className="max-w-64">{description}</TooltipContent>
    </Tooltip>
  );
}

/** Label row (label, source badge, lock) + control + error, with ARIA wiring like FormField. */
export function MetaField({
  label,
  field,
  locked,
  willLock,
  onToggleLock,
  error,
  hint,
  children,
  className,
}: {
  label: string;
  field?: Pick<MetadataField, "source">;
  locked?: boolean;
  willLock?: boolean;
  onToggleLock?: () => void;
  error?: string | null;
  hint?: ReactNode;
  children: (props: FieldControlProps) => ReactNode;
  className?: string;
}) {
  const id = useId();
  const errorId = error ? `${id}-error` : undefined;
  const hintId = hint ? `${id}-hint` : undefined;
  return (
    <div className={cn("grid min-w-0 content-start gap-1.5", className)}>
      <div className="flex min-w-0 items-center gap-1.5">
        <Label htmlFor={id} className="truncate text-sm font-medium">
          {label}
        </Label>
        <SourceBadge field={willLock ? { source: "user" } : field} />
        {onToggleLock && (
          <span className="ml-auto">
            <LockToggle locked={Boolean(locked)} willLock={willLock} onToggle={onToggleLock} fieldLabel={label} />
          </span>
        )}
      </div>
      {children({ id, "aria-invalid": error ? true : undefined, "aria-describedby": [errorId, hintId].filter(Boolean).join(" ") || undefined })}
      {error && (
        <p id={errorId} role="alert" className="text-[0.8rem] text-destructive">
          {error}
        </p>
      )}
      {hint && (
        <div id={hintId} className="text-[0.8rem] text-muted-foreground">
          {hint}
        </div>
      )}
    </div>
  );
}

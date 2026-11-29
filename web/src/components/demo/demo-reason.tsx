"use client";

import { FlaskConical } from "lucide-react";
import { useId, type ReactNode } from "react";
import { DEMO_REASON, type DemoFeature } from "@/lib/auth/demo";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { cn } from "@/lib/utils";

/**
 * Helper text next to a control a demo guest can't use ("Not available in the demo"). Point the control's
 * `aria-describedby` at `id` so screen readers hear why it's disabled.
 */
export function DemoReason({ id, className }: { id?: string; className?: string }) {
  return (
    <span id={id} className={cn("inline-flex items-center gap-1.5 text-xs text-muted-foreground", className)} data-testid="demo-restricted">
      <FlaskConical className="size-3.5 shrink-0" aria-hidden />
      {DEMO_REASON}
    </span>
  );
}

/** `DemoReason` only when you're a guest that can't use `feature`. */
export function DemoNote({ feature, id, className }: { feature: DemoFeature; id?: string; className?: string }) {
  const restricted = useDemoRestriction(feature);
  if (!restricted) return null;
  return <DemoReason id={id} className={className} />;
}

export interface DemoControlProps {
  /** True for a guest that can't use the feature: disable the control. */
  disabled: boolean;
  "aria-describedby"?: string;
}

/**
 * A control that demo guests see switched off: the render function gets `disabled` and `aria-describedby`, and the
 * reason is shown next to it. For everyone else it renders the control as it is.
 */
export function DemoAware({ feature, children, className }: { feature: DemoFeature; children: (demo: DemoControlProps) => ReactNode; className?: string }) {
  const restricted = useDemoRestriction(feature);
  const id = useId();
  if (!restricted) return <>{children({ disabled: false })}</>;
  return (
    <span className={cn("inline-flex flex-wrap items-center gap-x-2 gap-y-1", className)}>
      {children({ disabled: true, "aria-describedby": id })}
      <DemoReason id={id} />
    </span>
  );
}

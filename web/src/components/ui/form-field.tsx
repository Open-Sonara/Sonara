"use client";

import { useId, type ReactNode } from "react";
import { cn } from "@/lib/utils";
import { Label } from "./label";

export interface FieldControlProps {
  id: string;
  "aria-invalid": boolean | undefined;
  "aria-describedby": string | undefined;
}

interface FormFieldProps {
  label: ReactNode;
  /** Renders the control; spread the given props onto it so label, hint and error are wired up. */
  children: (props: FieldControlProps) => ReactNode;
  hint?: ReactNode;
  error?: string | null;
  optional?: boolean;
  className?: string;
  id?: string;
}

/** Label + control + hint + error with correct ARIA wiring. */
export function FormField({ label, children, hint, error, optional, className, id: idProp }: FormFieldProps) {
  const autoId = useId();
  const id = idProp ?? autoId;
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [errorId, hintId].filter(Boolean).join(" ") || undefined;
  return (
    <div className={cn("grid content-start gap-1.5", className)}>
      <Label htmlFor={id} className="text-sm font-medium">
        {label}
        {optional && <span className="font-normal text-muted-foreground"> (optional)</span>}
      </Label>
      {children({ id, "aria-invalid": error ? true : undefined, "aria-describedby": describedBy })}
      {error && (
        <p id={errorId} className="text-[0.8rem] text-destructive" role="alert">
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

interface SwitchRowProps {
  title: ReactNode;
  description?: ReactNode;
  control: (props: { id: string; "aria-describedby": string | undefined }) => ReactNode;
  className?: string;
  disabled?: boolean;
}

/** A labelled toggle row: title + description on the left, switch on the right. */
export function SwitchRow({ title, description, control, className, disabled }: SwitchRowProps) {
  const id = useId();
  const descId = description ? `${id}-desc` : undefined;
  return (
    <div className={cn("flex items-start justify-between gap-4 py-3", disabled && "opacity-60", className)}>
      <div className="grid gap-0.5">
        <Label htmlFor={id} className="text-sm font-medium">
          {title}
        </Label>
        {description && (
          <p id={descId} className="text-[0.8rem] text-muted-foreground">
            {description}
          </p>
        )}
      </div>
      <div className="pt-0.5">{control({ id, "aria-describedby": descId })}</div>
    </div>
  );
}

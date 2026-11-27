import { AlertCircle } from "lucide-react";
import { Children, type ReactNode } from "react";
import { cn } from "@/lib/utils";

/** Form-level error message, announced to assistive technology. */
export function FormAlert({ children, className }: { children: ReactNode; className?: string }) {
  // Hide when every child is empty (null, false, ""), e.g. {error}{extra && …}.
  if (Children.toArray(children).length === 0) return null;
  return (
    <div
      role="alert"
      className={cn("flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2.5 text-sm", className)}
    >
      <AlertCircle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
      <div>{children}</div>
    </div>
  );
}

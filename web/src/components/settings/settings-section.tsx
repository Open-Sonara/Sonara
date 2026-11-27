import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/** A titled settings card. */
export function SettingsSection({
  title,
  description,
  children,
  footer,
  className,
  id,
}: {
  title: string;
  description?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  className?: string;
  id?: string;
}) {
  const headingId = id ? `${id}-title` : undefined;
  return (
    <section id={id} aria-labelledby={headingId} className={cn("grid min-w-0 grid-cols-1 gap-5 rounded-2xl border bg-card p-5 md:p-6", className)}>
      <header className="grid gap-1">
        <h2 id={headingId} className="text-base font-semibold tracking-tight">
          {title}
        </h2>
        {description && <p className="text-sm text-muted-foreground text-pretty">{description}</p>}
      </header>
      {children}
      {footer && <footer className="flex flex-wrap items-center justify-end gap-2 border-t pt-4">{footer}</footer>}
    </section>
  );
}

export function PageIntro({ title, description, actions }: { title: string; description?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3 pb-1">
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
        {description && <p className="max-w-2xl text-sm text-muted-foreground text-pretty">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </div>
  );
}

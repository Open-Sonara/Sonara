import type { ReactNode } from "react";
import { SonaraLogo } from "@/components/layout/logo";

/** Centred card layout for sign-in, registration and setup sign-in. `backdrop` goes behind everything (the sign-in page's theme image). */
export function AuthCard({ title, description, children, footer, backdrop }: { title: string; description?: ReactNode; children: ReactNode; footer?: ReactNode; backdrop?: ReactNode }) {
  return (
    <main className="relative grid min-h-dvh place-items-center overflow-hidden px-4 py-10">
      {backdrop}
      <div
        aria-hidden
        className="pointer-events-none absolute inset-x-0 top-0 h-[480px] bg-[radial-gradient(ellipse_60%_60%_at_50%_0%,color-mix(in_oklab,var(--brand)_14%,transparent),transparent)]"
      />
      <div className="relative grid w-full max-w-sm gap-6 animate-fade-in">
        <SonaraLogo className="justify-self-center" markClassName="size-7" />
        <div className="grid gap-5 rounded-2xl border bg-card p-6 shadow-[0_1px_0_0_color-mix(in_oklab,var(--foreground)_4%,transparent)_inset] sm:p-7">
          <div className="grid gap-1.5 text-center">
            <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
            {description && <div className="text-sm text-muted-foreground text-pretty">{description}</div>}
          </div>
          {children}
        </div>
        {footer && <div className="text-center text-sm text-muted-foreground">{footer}</div>}
      </div>
    </main>
  );
}

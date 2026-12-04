import { Skeleton } from "@/components/ui/skeleton";

/** Placeholder with the app shell's shape while gating resolves. */
export function AppShellSkeleton() {
  return (
    <div role="status" aria-busy="true" className="flex h-dvh flex-col overflow-hidden pt-safe">
      <span className="sr-only">Loading Sonara…</span>
      <div className="flex min-h-0 flex-1">
        <aside className="hidden w-64 shrink-0 flex-col gap-3 border-r bg-sidebar p-4 md:flex" aria-hidden>
          <Skeleton className="h-7 w-28" />
          <div className="mt-4 grid gap-2">
            {Array.from({ length: 8 }, (_, i) => (
              <Skeleton key={i} className="h-8 w-full" />
            ))}
          </div>
        </aside>
        <div className="flex-1 p-4 md:p-8" aria-hidden>
          <Skeleton className="h-9 w-64" />
          <Skeleton className="mt-3 h-4 w-80 max-w-full" />
          <div className="mt-8 grid gap-4 lg:grid-cols-2">
            <Skeleton className="h-40" />
            <Skeleton className="h-40" />
          </div>
        </div>
      </div>
      <div className="h-16 border-t bg-sidebar md:h-20" aria-hidden />
    </div>
  );
}

/** Placeholder for centred auth / setup cards. */
export function CenteredCardSkeleton() {
  return (
    <div role="status" aria-busy="true" className="grid min-h-dvh place-items-center px-4">
      <span className="sr-only">Loading…</span>
      <div className="grid w-full max-w-md gap-4" aria-hidden>
        <Skeleton className="h-7 w-28" />
        <Skeleton className="h-80 w-full rounded-2xl" />
      </div>
    </div>
  );
}

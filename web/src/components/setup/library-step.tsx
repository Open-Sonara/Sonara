"use client";

import { useQuery } from "@tanstack/react-query";
import { Info } from "lucide-react";
import { LibraryRootsManager } from "@/components/settings/library-roots-manager";
import { libraryApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { StepFooter, StepHeader } from "./step-layout";

export function LibraryStep({ onNext }: { onNext: () => void }) {
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots });
  const empty = roots.isSuccess && roots.data.items.length === 0;
  return (
    <div className="grid gap-6">
      <StepHeader
        title="Where is your music?"
        description="Add the folders that hold your music. Mark folders read-only if Sonara should never change them; a managed folder is where Sonara may place music it acquires."
      />
      <LibraryRootsManager />
      {empty && (
        <div className="flex items-start gap-2.5 rounded-xl bg-muted/60 p-3 text-sm text-muted-foreground">
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
          <p>
            You can continue without a library folder. Sonara will start empty, and you can add folders any time under
            Settings → Library folders.
          </p>
        </div>
      )}
      <StepFooter primaryType="button" onPrimary={onNext} primaryLabel={empty ? "Continue without music" : "Continue"} primaryDisabled={roots.isPending} />
    </div>
  );
}

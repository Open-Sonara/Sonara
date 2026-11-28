"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { compilationsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";

/** "Split into tracks…": start a compilation import from a library track and open the editor. */
export function useSplitTrack() {
  const router = useRouter();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (trackId: string) => compilationsApi.create({ track_id: trackId }),
    onSuccess: (imp) => {
      void queryClient.invalidateQueries({ queryKey: ["compilations"] });
      router.push(`/compilations/${imp.id}`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start the compilation import.")),
  });
}

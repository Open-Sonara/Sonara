"use client";

import { useQuery } from "@tanstack/react-query";
import { tagsApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";

export function useTags() {
  return useQuery({ queryKey: queryKeys.tags, queryFn: tagsApi.list, staleTime: 60_000 });
}
